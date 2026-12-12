"""test_codex_index.py 用合成的 SQLite 表验证工作区、项目目录与会话标题关联。"""

from contextlib import closing  # 标准库 contextlib 模块，使每个模拟数据库在读取前关闭。
import os  # 标准库 os 模块，用环境变量隔离本机真实 Codex 目录。
from pathlib import Path  # 标准库 pathlib 模块，组合临时数据库和共享目录路径。
import sqlite3  # 标准库 SQLite 模块，用最小测试表模拟不同版本的客户端。
from tempfile import TemporaryDirectory  # 标准库 tempfile 模块，测试结束后清理合成数据。
import unittest  # 标准库 unittest 框架，独立运行每种边界情况。
from unittest.mock import patch  # 标准库 mock 工具，结束测试时自动恢复环境变量。

from ai_plugin.codex_index import codex_index  # 项目 codex_index 模块，读取合成的标题和工作区。
from ai_plugin.project_catalog import projects_for_platform, save_chatgpt_projects  # 项目清单合并与保存接口。


class CodexIndexTests(unittest.TestCase):
    """每个用例都创建全新目录，既不访问真实会话，也不依赖本机账号。"""

    def setUp(self):
        """将项目和共享目录分开，并让界面读取函数只使用本次测试的数据。"""
        base = Path(__file__).resolve().parents[1]
        temp = self.enterContext(TemporaryDirectory(dir=base, prefix=".build-codex-index-"))
        self.root = Path(temp) / "客户端"
        self.root.mkdir()
        self.path = self.root / "state_5.sqlite"
        self.output = Path(temp) / "归档"
        self.output.mkdir()
        self.enterContext(patch.dict(os.environ, {"CODEX_HOME": str(self.root)}))

    def _create(self, projects, roots, threads):
        """用参数绑定写入三组测试行，特意允许列类型变化和重复目录。"""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE projects (id, name);
                CREATE TABLE project_roots (project_id, path);
                CREATE TABLE threads (id, title, cwd, project_id);
            """)
            db.executemany("INSERT INTO projects VALUES (?, ?)", projects)
            db.executemany("INSERT INTO project_roots VALUES (?, ?)", roots)
            db.executemany("INSERT INTO threads VALUES (?, ?, ?, ?)", threads)

    def test_windows_paths_and_nested_projects(self):
        """规范化长路径和 UNC 前缀，按完整目录层级匹配最近的根，不能靠相似名称猜测。"""
        self._create(
            [("a", "上层"), ("b", "子目录"), ("c", "共享盘")],
            [("a", r"D:\工作"), ("b", r"\\?\D:\工作\repo"), ("c", r"\\server\share\资料")],
            [("normal", "本机", "d:/工作/REPO/old/../src", None),
             ("long", "长路径", r"\\?\D:\工作\其他", None),
             ("remote", "共享", r"\\?\UNC\SERVER\share\资料\记录", None),
             ("similar", "相似路径", r"D:\工作2\repo", None),
             ("other", "不同磁盘", r"E:\工作\repo", None)],
        )
        records, _ = codex_index(self.root)
        self.assertEqual(records["normal"], ("本机", "@codex/b"))
        self.assertEqual(records["long"][1], "@codex/a")
        self.assertEqual(records["remote"][1], "@codex/c")
        self.assertEqual(records["similar"][1], r"D:\工作2\repo")
        self.assertEqual(records["other"][1], r"E:\工作\repo")

    def test_ambiguity_and_explicit_ids(self):
        """共享工作区有多个项目时保留原路径，显式编号则优先于工作区推断。"""
        cwd = r"\\?\D:\work\repo\src"
        self._create(
            [(0, "父目录"), ("one", "一"), ("two", "二")],
            [(0, r"D:\work"), ("one", "D:/WORK/repo"), ("two", r"d:\work\repo")],
            [("ambiguous", "", cwd, None), ("chosen", "", cwd, "two"),
             ("number", "", cwd, 0), ("unknown", "", r"D:\work", "removed"),
             ("cloud", "", r"D:\work", "g-p-source")],
        )
        records, _ = codex_index(self.root)
        self.assertEqual(records["ambiguous"][1], cwd)
        self.assertEqual(records["chosen"][1], "@codex/two")
        self.assertEqual(records["number"][1], "@codex/0")
        self.assertEqual(records["unknown"][1], r"D:\work")
        self.assertEqual(records["cloud"][1], "@chatgpt/g-p-source")

    def test_catalog_merges_only_same_stable_id(self):
        """相同云项目编号只保留一次，名称相同的本地项目仍可单独选择。"""
        self._create(
            [("g-p-active", "旧名称"), ("local", "同名")],
            [("g-p-active", r"D:\work"), ("g-p-active", "d:/work")],
            [("assigned", "标题", "", "g-p-active"), ("root", "目录", r"D:\work", None)],
        )
        save_chatgpt_projects(self.output, [{"id": "g-p-active", "name": "同名"}])
        projects = projects_for_platform(self.output, "chatgpt")
        self.assertEqual([(p.key, p.name) for p in projects],
                         [("@chatgpt/g-p-active", "同名"), ("@codex/local", "同名")])
        records, _ = codex_index(self.root)
        self.assertEqual(records["assigned"][1], records["root"][1])
        self.assertEqual(records["assigned"][1], projects[0].key)

    def test_missing_columns_and_invalid_values(self):
        """项目根目录缺列或个别值类型错误，仍应读取其余有效标题和项目。"""
        self._create(
            [(7, "数字项目"), (b"bad", "损坏项"), ("invalid", b"bad")],
            [(7, b"bad")],
            [("ok", "中文标题", "", 7), ("broken", b"bad", 7, b"bad"), (None, "", "", None)],
        )
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE project_roots RENAME COLUMN path TO old_path")
            db.execute("ALTER TABLE threads RENAME COLUMN cwd TO old_cwd")
        self.assertEqual(codex_index(self.root), (
            {"ok": ("中文标题", "@codex/7"), "broken": ("", "")}, {"@codex/7": "数字项目"},
        ))

    def test_unavailable_database_and_damaged_catalog(self):
        """客户端暂时没有状态库、状态库损坏或云目录损坏时，另一个来源保持可读。"""
        save_chatgpt_projects(self.output, [{"id": "g-p-one", "name": "云项目"}])
        self.assertEqual(codex_index(self.root), ({}, {}))
        self.assertFalse(self.path.exists())
        self.path.write_bytes(b"invalid database")
        self.assertEqual(codex_index(self.root), ({}, {}))
        self.assertEqual(projects_for_platform(self.output, "chatgpt")[0].name, "云项目")
        self.path.unlink()
        self._create([("local", "本地项目")], [], [])
        catalog = self.output / ".ai-plugin" / "chatgpt-projects.json"
        catalog.write_bytes(b"[")
        self.assertEqual(projects_for_platform(self.output, "chatgpt")[0].name, "本地项目")
        self.assertEqual(catalog.read_bytes(), b"[")
