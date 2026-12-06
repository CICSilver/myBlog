# tests/test_poetry.py
# -*- coding: utf-8 -*-
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from app import create_app
from app.auth import ADMIN_SESSION_KEY, CSRF_SESSION_KEY
from app.poetry import (
    PoetryManager,
    get_poetry_manager,
    get_daily_poem,
    load_poems_dataset,
    load_user_data,
    save_user_data,
    _is_text_in_poem,
    WEIGHT_DELTA_POEM_LIKE,
    WEIGHT_DELTA_EXCERPT_LIKE,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REAL_POEMS_PATH = PROJECT_ROOT / "app" / "data" / "poems.json"

APPROVED_DYNASTIES = {"汉魏六朝", "唐代", "五代", "北宋", "南宋", "金代", "元代", "明代", "清代"}
APPROVED_STYLES = {"清丽婉约", "澄澈疏朗", "清骨入神", "俊逸风骨", "纤巧灵动", "纯粹深情"}
APPROVED_MOODS = {"幽微相思", "别后怀人", "独立清醒", "苍茫通达", "恬淡隐逸", "微寒羁旅", "闲愁清冷"}
APPROVED_THEMES = {
    "春水飞花", "梅雪孤枝", "秋风夜雨", "风雪千山",
    "烟火残棋", "孤星明月", "松花烹茶", "青帘画屏", "秋色澄明",
}


class TestPoetryDatasetIntegrity(unittest.TestCase):
    """维度 1：诗词数据集与四维正交标签完整性测试"""

    def setUp(self):
        self.assertTrue(REAL_POEMS_PATH.exists(), f"诗词数据集文件不存在: {REAL_POEMS_PATH}")
        with open(REAL_POEMS_PATH, "r", encoding="utf-8") as f:
            self.data = json.load(f)

    def test_total_poem_count_is_exactly_32(self):
        """严格校验数据集总量为 365 首（全年每日一诗零重复典藏）"""
        poems = self.data.get("poems", [])
        self.assertEqual(len(poems), 365, f"诗词数量应严格为 365 首，当前实际为 {len(poems)}")
        self.assertEqual(self.data.get("total"), 365)

    def test_unique_poem_ids(self):
        """确保所有诗词 ID 唯一无重复且遵循 poem_XX 规范"""
        poems = self.data.get("poems", [])
        ids = [p["id"] for p in poems if "id" in p]
        self.assertEqual(len(ids), 365)
        self.assertEqual(len(set(ids)), 365, "存在重复的诗词 ID")
        for pid in ids:
            self.assertTrue(pid.startswith("poem_"), f"ID 命名格式异常: {pid}")

    def test_required_fields_present_and_non_empty(self):
        """确保每首诗词的所有必填字段存在且非空"""
        required_fields = [
            "id", "dynasty", "author", "title", "content",
            "highlight", "commentary", "tags", "is_handwritten"
        ]
        for poem in self.data["poems"]:
            poem_id = poem.get("id", "UNKNOWN")
            for field in required_fields:
                self.assertIn(field, poem, f"诗词 {poem_id} 缺失必填字段: {field}")

            # content 必须是非空列表且各行为字符串
            self.assertIsInstance(poem["content"], list, f"诗词 {poem_id} content 必须为列表")
            self.assertGreater(len(poem["content"]), 0, f"诗词 {poem_id} content 不能为空")
            for line in poem["content"]:
                self.assertIsInstance(line, str)
                self.assertGreater(len(line.strip()), 0)

            # highlight 必须为非空字符串
            self.assertIsInstance(poem["highlight"], str)
            self.assertGreater(len(poem["highlight"].strip()), 0)

            # commentary 必须为非空微评
            self.assertIsInstance(poem["commentary"], str)
            self.assertGreater(len(poem["commentary"].strip()), 0)

            # is_handwritten 必须是布尔值
            self.assertIsInstance(poem["is_handwritten"], bool)

    def test_four_dimensional_orthogonal_tags(self):
        """严格校验四维标签正交性：dynasty、style、mood、theme"""
        for poem in self.data["poems"]:
            poem_id = poem.get("id")
            tags = poem.get("tags", {})
            self.assertIn("dynasty", tags, f"{poem_id} 缺失朝代标签")
            self.assertIn("style", tags, f"{poem_id} 缺失风格标签")
            self.assertIn("mood", tags, f"{poem_id} 缺失意境标签")
            self.assertIn("theme", tags, f"{poem_id} 缺失意象物候标签")

            self.assertIn(tags["dynasty"], APPROVED_DYNASTIES, f"{poem_id} 朝代标签无效: {tags['dynasty']}")
            self.assertIn(tags["style"], APPROVED_STYLES, f"{poem_id} 风格标签无效: {tags['style']}")
            self.assertIn(tags["mood"], APPROVED_MOODS, f"{poem_id} 意境标签无效: {tags['mood']}")
            self.assertIn(tags["theme"], APPROVED_THEMES, f"{poem_id} 意象标签无效: {tags['theme']}")

    def test_handwritten_flag_integrity(self):
        """校验亲笔手抄/黄金标杆标记：13 首手抄篇目为 True，其余为 False"""
        poems = self.data["poems"]
        handwritten_count = sum(1 for p in poems if p.get("is_handwritten") is True)
        self.assertEqual(handwritten_count, 13, f"亲笔手抄应为 13 首，实际为 {handwritten_count}")


class TestPoetryUserDataPersistence(unittest.TestCase):
    """维度 2：服务端偏好加载、初始化与容错测试"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.test_user_data_path = Path(self.temp_dir.name) / "poetry_user_data.json"
        self.manager = PoetryManager(
            poems_path=str(REAL_POEMS_PATH),
            user_data_path=str(self.test_user_data_path)
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_fallback_when_file_does_not_exist(self):
        """当用户偏好文件不存在时，优雅降级返回默认空状态而不抛出异常"""
        self.assertFalse(self.test_user_data_path.exists())
        prefs = self.manager.get_user_preferences()
        self.assertEqual(prefs["liked_poem_ids"], [])
        self.assertEqual(prefs["liked_excerpts"], [])
        self.assertEqual(prefs["tag_weights"], {})
        self.assertEqual(prefs["history_count"], 0)

    def test_directory_auto_creation_on_first_save(self):
        """当父级目录不存在时，自动递归创建目录并成功落盘"""
        nested_path = Path(self.temp_dir.name) / "sub1" / "sub2" / "user_data.json"
        manager = PoetryManager(poems_path=str(REAL_POEMS_PATH), user_data_path=str(nested_path))
        manager.record_interaction("poem_01", "view")
        self.assertTrue(nested_path.exists())

    def test_corrupted_json_recovery(self):
        """当持久化文件意外损坏（截断非法 JSON）时，安全降级而不崩溃"""
        with open(self.test_user_data_path, "w", encoding="utf-8") as f:
            f.write("{ invalid json corrupted ...")
        prefs = self.manager.get_user_preferences()
        self.assertIsInstance(prefs, dict)
        self.assertEqual(prefs["liked_poem_ids"], [])

    def test_atomic_save_and_reload(self):
        """验证原子写入后文件符合规范且能完整 reload"""
        data = {
            "version": 1,
            "liked_poem_ids": ["poem_01"],
            "liked_excerpts": [],
            "tag_weights": {"清丽婉约": 2.0},
            "interaction_history": []
        }
        save_user_data(data, user_data_path=str(self.test_user_data_path))
        loaded = load_user_data(str(self.test_user_data_path))
        self.assertEqual(loaded["liked_poem_ids"], ["poem_01"])
        self.assertEqual(loaded["tag_weights"], {"清丽婉约": 2.0})


class TestPoetryLikeAndUnlike(unittest.TestCase):
    """维度 3：整首诗词点赞与取消点赞 API 及幂等性测试"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.test_user_data_path = Path(self.temp_dir.name) / "poetry_user_data.json"
        self.manager = PoetryManager(
            poems_path=str(REAL_POEMS_PATH),
            user_data_path=str(self.test_user_data_path)
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_like_poem_persists_and_updates_weights(self):
        """点赞整篇诗词：正确添加 ID、按标签增量更新权重并持久化 (+2.0)"""
        result = self.manager.record_poem_like("poem_01", "like")
        self.assertTrue(result["liked"])
        self.assertIn("poem_01", self.manager.get_user_preferences()["liked_poem_ids"])

        weights = result["updated_tag_weights"]
        self.assertEqual(weights.get("清丽婉约"), WEIGHT_DELTA_POEM_LIKE)
        self.assertEqual(weights.get("北宋"), WEIGHT_DELTA_POEM_LIKE)
        self.assertEqual(weights.get("幽微相思"), WEIGHT_DELTA_POEM_LIKE)
        self.assertEqual(weights.get("梅雪孤枝"), WEIGHT_DELTA_POEM_LIKE)

    def test_like_poem_is_idempotent(self):
        """重复对同一首诗执行 like，不产生重复 ID 且权重不重复叠加"""
        self.manager.record_poem_like("poem_01", "like")
        self.manager.record_poem_like("poem_01", "like")
        liked_ids = self.manager.get_user_preferences()["liked_poem_ids"]
        self.assertEqual(liked_ids.count("poem_01"), 1)
        weights = self.manager.get_user_preferences()["tag_weights"]
        self.assertEqual(weights.get("清丽婉约"), WEIGHT_DELTA_POEM_LIKE)

    def test_unlike_poem_removes_id_and_decrements_weights(self):
        """取消点赞：移除 ID 并扣减对应标签权重（不低于下限并清理）"""
        self.manager.record_poem_like("poem_01", "like")
        result = self.manager.record_poem_like("poem_01", "unlike")
        self.assertFalse(result["liked"])
        self.assertNotIn("poem_01", self.manager.get_user_preferences()["liked_poem_ids"])
        weights = self.manager.get_user_preferences()["tag_weights"]
        self.assertNotIn("清丽婉约", weights)

    def test_unlike_when_not_liked_is_safe(self):
        """在未点赞状态下取消点赞，静默成功且不产生负权重"""
        result = self.manager.record_poem_like("poem_01", "unlike")
        self.assertFalse(result["liked"])
        weights = self.manager.get_user_preferences()["tag_weights"]
        self.assertEqual(weights, {})


class TestPoetryExcerptLike(unittest.TestCase):
    """维度 4：朱笔圈点词句点赞与取消点赞测试"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.test_user_data_path = Path(self.temp_dir.name) / "poetry_user_data.json"
        self.manager = PoetryManager(
            poems_path=str(REAL_POEMS_PATH),
            user_data_path=str(self.test_user_data_path)
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_excerpt_like_records_line_detail(self):
        """圈点词句：包含 text、poem_id、title、author、tags 与时间戳 (+1.0)"""
        text = "柳垂江上影，梅谢雪中枝。"
        result = self.manager.record_excerpt_like("poem_01", text, "like")
        self.assertTrue(result["liked"])
        excerpt = result["excerpt"]
        self.assertEqual(excerpt["poem_id"], "poem_01")
        self.assertEqual(excerpt["text"], text)
        self.assertIn("timestamp", excerpt)
        self.assertEqual(result["updated_tag_weights"]["清丽婉约"], WEIGHT_DELTA_EXCERPT_LIKE)

    def test_excerpt_like_validates_text_belongs_to_poem(self):
        """圈点词句若不在诗词正文中，抛出 ValueError"""
        with self.assertRaises(ValueError):
            self.manager.record_excerpt_like("poem_01", "绝不可能存在的乱入诗句", "like")

    def test_excerpt_like_is_idempotent(self):
        """重复圈点相同句子不产生重复项"""
        text = "柳垂江上影，梅谢雪中枝。"
        self.manager.record_excerpt_like("poem_01", text, "like")
        self.manager.record_excerpt_like("poem_01", text, "like")
        excerpts = self.manager.get_user_preferences()["liked_excerpts"]
        self.assertEqual(len(excerpts), 1)
        self.assertEqual(self.manager.get_user_preferences()["tag_weights"]["清丽婉约"], WEIGHT_DELTA_EXCERPT_LIKE)

    def test_excerpt_unlike_removes_from_list(self):
        """取消词句圈点：从已圈点列表中正确移除"""
        text = "柳垂江上影，梅谢雪中枝。"
        self.manager.record_excerpt_like("poem_01", text, "like")
        self.manager.record_excerpt_like("poem_01", text, "unlike")
        excerpts = self.manager.get_user_preferences()["liked_excerpts"]
        self.assertEqual(len(excerpts), 0)
        self.assertNotIn("清丽婉约", self.manager.get_user_preferences()["tag_weights"])

    def test_recalculate_tag_weights_consistency(self):
        """混合全篇点赞与词句圈点后，全量对账重算与实时更新完全吻合"""
        self.manager.record_poem_like("poem_01", "like")  # +2.0
        self.manager.record_excerpt_like("poem_01", "柳垂江上影，梅谢雪中枝。", "like")  # +1.0
        self.manager.record_poem_like("poem_02", "like")  # +2.0 (包含清丽婉约)

        realtime_weights = self.manager.get_user_preferences()["tag_weights"]
        recalculated = self.manager.recalculate_tag_weights()
        self.assertEqual(realtime_weights, recalculated)
        # 清丽婉约: 2.0 (poem_01) + 1.0 (excerpt) + 2.0 (poem_02) = 5.0
        self.assertEqual(recalculated.get("清丽婉约"), 5.0)

    def test_excerpt_pure_chinese_punctuation_rejected(self):
        """圈点纯中文标点必须被拒绝且返回明确错误提示，不产生脏数据"""
        poem = self.manager.get_poem_by_id("poem_01")
        for p in ["，", "。", "！", "？", "、", "；", "：", "“", "”", "‘", "’", "（）", "《》", "——", "……"]:
            with self.subTest(p=p):
                self.assertFalse(_is_text_in_poem(p, poem))
                with self.assertRaises(ValueError) as ctx:
                    self.manager.record_excerpt_like("poem_01", p, "like")
                self.assertEqual(str(ctx.exception), "圈点词句不能仅包含标点符号或空白")
        self.assertEqual(self.manager.get_user_preferences()["liked_excerpts"], [])
        self.assertEqual(self.manager.get_user_preferences()["tag_weights"], {})

    def test_excerpt_pure_ascii_punctuation_rejected(self):
        """圈点纯 ASCII 标点符号必须被拒绝"""
        poem = self.manager.get_poem_by_id("poem_01")
        for p in [",", ".", "!", "?", ";", ":", "\"", "'", " , . ! ? ; : "]:
            with self.subTest(p=p):
                self.assertFalse(_is_text_in_poem(p, poem))
                with self.assertRaises(ValueError) as ctx:
                    self.manager.record_excerpt_like("poem_01", p, "like")
                self.assertEqual(str(ctx.exception), "圈点词句不能仅包含标点符号或空白")

    def test_excerpt_pure_whitespace_rejected(self):
        """圈点纯空白字符必须被拒绝"""
        poem = self.manager.get_poem_by_id("poem_01")
        for ws in ["", " ", "   ", "\t", "\n", "\r\n", "\u3000", "\xa0", " \t \u3000 \n "]:
            with self.subTest(ws=repr(ws)):
                self.assertFalse(_is_text_in_poem(ws, poem))
                with self.assertRaises(ValueError) as ctx:
                    self.manager.record_excerpt_like("poem_01", ws, "like")
                self.assertEqual(str(ctx.exception), "圈点词句内容不能为空")

    def test_excerpt_mixed_punctuation_and_whitespace_rejected(self):
        """圈点混合标点与空白字符必须被拒绝"""
        poem = self.manager.get_poem_by_id("poem_01")
        for mix in [" ， ", " \t 。 \n ", "，。！？、", " , . ? ! \u3000 "]:
            with self.subTest(mix=repr(mix)):
                self.assertFalse(_is_text_in_poem(mix, poem))
                with self.assertRaises(ValueError) as ctx:
                    self.manager.record_excerpt_like("poem_01", mix, "like")
                self.assertEqual(str(ctx.exception), "圈点词句不能仅包含标点符号或空白")

    def test_excerpt_genuine_poetic_phrases_and_variations(self):
        """真实诗词名句、短语、带引号或英文标点的选段均能正常圈点"""
        poem = self.manager.get_poem_by_id("poem_01")
        valid_cases = [
            "柳垂江上影，梅谢雪中枝。",          # 原文带标点完整行
            "柳垂江上影",                      # 逗号前半句
            "梅谢雪中枝",                      # 逗号后半句
            "柳垂江上影,梅谢雪中枝",            # 英文标点替换
            "“柳垂江上影”",                    # 带中文引号
            "《东溪春近好同归》",              # 带书名号
            "浅酒欲邀谁劝——深情惟有君知",       # 带破折号
            "  \n 柳垂江上影，梅谢雪中枝。 \t ",  # 带首尾空白
            "柳垂  江上影",                    # 包含内部空格
            "柳垂\u3000江上影",                # 包含全角空格
            "深情惟有君知。\n东溪春近好同归。",   # 跨行带换行
            "深情惟有君知东溪春近",             # 跨行连续子串
            "浅酒",                           # 2 字意境词
            "梅",                            # 1 字诗眼
        ]
        for vc in valid_cases:
            with self.subTest(case=vc):
                self.assertTrue(_is_text_in_poem(vc, poem))

    def test_excerpt_invalid_phrases_and_safety(self):
        """错别字、乱序文本、其他诗词内容及超长字符串安全拦截"""
        poem = self.manager.get_poem_by_id("poem_01")
        invalid_cases = [
            "柳垂河上影，梅谢雪中枝。",           # 错别字
            "知君有惟情深",                     # 乱序
            "身外闲愁空满，眼中欢事常稀。",       # 其他诗词
            "床前明月光，疑是地上霜",            # 无关诗句
            "长" * 10000,                     # 超长字符串
            "柳垂[江]上影",                    # 非诗词方括号
            "(浅酒欲邀谁劝)",                  # 非诗词圆括号
        ]
        for ic in invalid_cases:
            with self.subTest(case=ic):
                self.assertFalse(_is_text_in_poem(ic, poem))
                with self.assertRaises(ValueError):
                    self.manager.record_excerpt_like("poem_01", ic, "like")


class TestTagWeightConvergenceAndRecommendation(unittest.TestCase):
    """维度 5：标签权重计算、收敛性与 Softmax 抽卡分布测试"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.test_user_data_path = Path(self.temp_dir.name) / "poetry_user_data.json"
        self.manager = PoetryManager(
            poems_path=str(REAL_POEMS_PATH),
            user_data_path=str(self.test_user_data_path)
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_softmax_probabilities_sum_to_one(self):
        """Softmax 计算得出的抽卡概率分布之和严格等于 1.0"""
        probs = self.manager.compute_recommendation_probabilities()
        self.assertEqual(len(probs), 365)
        total_prob = sum(probs.values())
        self.assertAlmostEqual(total_prob, 1.0, places=5)

    def test_convergence_toward_repeatedly_liked_style(self):
        """连续点赞具有特定风格的诗词后，该风格诗词的抽中概率显著高于其他风格"""
        # 点赞多首“清丽婉约”诗词
        self.manager.record_poem_like("poem_01", "like") # 晏几道 (清丽婉约)
        self.manager.record_poem_like("poem_02", "like") # 晏几道 (清丽婉约)
        self.manager.record_poem_like("poem_05", "like") # 秦观 (清丽婉约)

        probs = self.manager.compute_recommendation_probabilities()
        prob_wan_yue = probs["poem_01"]

        # 对比一首非婉约风格的诗词（如金代元好问俊逸风骨）
        other_poem_id = next(
            p["id"] for p in self.manager.get_all_poems()
            if p["tags"]["style"] != "清丽婉约"
        )
        self.assertGreater(prob_wan_yue, probs[other_poem_id])

    def test_exploration_diversity_margin_preserved(self):
        """即使从未被点赞的诗词，仍保持大于 0 的基础探索概率"""
        probs = self.manager.compute_recommendation_probabilities()
        for poem_id, p in probs.items():
            self.assertGreater(p, 0.0, f"诗词 {poem_id} 抽卡概率不得为 0")

    def test_pick_next_poem_returns_valid_poem(self):
        """pick_next_poem 能够返回合法的 Poem 字典"""
        poem = self.manager.pick_next_poem()
        self.assertIsNotNone(poem)
        self.assertIn("id", poem)
        self.assertIn("title", poem)

    def test_pick_next_poem_with_tag_filter(self):
        """带标签过滤的 pick_next_poem 返回符合条件的诗词"""
        poem = self.manager.pick_next_poem(tag_filter="清丽婉约")
        self.assertIsNotNone(poem)
        self.assertEqual(poem["tags"]["style"], "清丽婉约")


class TestInteractionLogging(unittest.TestCase):
    """维度 6：用户交互流水日志沉淀测试"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.test_user_data_path = Path(self.temp_dir.name) / "poetry_user_data.json"
        self.manager = PoetryManager(
            poems_path=str(REAL_POEMS_PATH),
            user_data_path=str(self.test_user_data_path)
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_record_flip_and_view_actions(self):
        """记录翻卡与查看行为，并在偏好中准确统计流水次数"""
        self.manager.record_interaction("poem_01", "view")
        self.manager.record_interaction("poem_01", "flip")
        self.manager.record_interaction("poem_02", "switch")

        prefs = self.manager.get_user_preferences()
        self.assertEqual(prefs["history_count"], 3)
        history = self.manager.get_interaction_history()
        self.assertEqual(len(history), 3)
        self.assertEqual(history[0]["action"], "view")
        self.assertEqual(history[1]["action"], "flip")

    def test_interaction_history_limit_to_1000(self):
        """流水超过 1000 条时 FIFO 淘汰最旧记录"""
        # 预先构造 999 条历史流水
        data = {
            "version": 1,
            "liked_poem_ids": [],
            "liked_excerpts": [],
            "tag_weights": {},
            "interaction_history": [
                {"id": f"evt_{i}", "poem_id": "poem_01", "action": "view", "timestamp": "2026-11-12T00:00:00Z"}
                for i in range(999)
            ]
        }
        save_user_data(data, user_data_path=str(self.test_user_data_path))

        # 再追加 5 条
        for _ in range(5):
            self.manager.record_interaction("poem_01", "view")

        history = self.manager.get_interaction_history()
        self.assertEqual(len(history), 1000)
        # 最早的记录应已被淘汰
        self.assertEqual(history[-1]["poem_id"], "poem_01")

    def test_invalid_action_raises_value_error(self):
        """非法动作类型抛出 ValueError"""
        with self.assertRaises(ValueError):
            self.manager.record_interaction("poem_01", "invalid_action_xyz")


class TestPoetryFlaskRoutes(unittest.TestCase):
    """维度 7：Flask 蓝图路由 HTTP 交互与响应码综合测试"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.test_user_data_path = Path(self.temp_dir.name) / "poetry_user_data.json"

        self.app = create_app()
        self.app.config.update(
            TESTING=True,
            POETRY_USER_DATA_PATH=str(self.test_user_data_path),
            POETRY_ALLOW_ANONYMOUS_WRITE=True,
        )
        self.test_manager = PoetryManager(
            poems_path=str(REAL_POEMS_PATH),
            user_data_path=str(self.test_user_data_path)
        )
        self.patcher = patch("app.routes.get_poetry_manager", return_value=self.test_manager)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.temp_dir.cleanup()

    @staticmethod
    def _login_admin(client, csrf_token=None):
        with client.session_transaction() as sess:
            sess[ADMIN_SESSION_KEY] = True
            if csrf_token:
                sess[CSRF_SESSION_KEY] = csrf_token

    def test_get_poetry_page_requires_admin_login_redirects_and_401(self):
        """未登录访问 /poetry 时浏览器 302 跳转登录页，JSON/XHR 请求返回 401"""
        with self.app.test_client() as client:
            res_html = client.get("/poetry", follow_redirects=False)
            self.assertEqual(res_html.status_code, 302)
            self.assertIn(self.app.config["ADMIN_LOGIN_PATH"], res_html.headers["Location"])
            self.assertIn("next=/poetry", res_html.headers["Location"])

            res_json = client.get("/poetry", headers={"Accept": "application/json"})
            self.assertEqual(res_json.status_code, 401)

    def test_get_poetry_page_returns_200_html(self):
        """管理员登录后 GET /poetry 能够正常渲染 HTML 诗斋主页"""
        with self.app.test_client() as client:
            self._login_admin(client)
            res = client.get("/poetry")
            self.assertEqual(res.status_code, 200)
            self.assertIn("text/html", res.content_type)
            html = res.get_data(as_text=True)
            self.assertIn("诗斋", html)

    def test_get_api_poetry_daily_returns_today_poem(self):
        """GET /api/poetry/daily 公开返回当天每日一诗与日期"""
        expected = self.test_manager.get_daily_poem()
        with self.app.test_client() as client:
            res = client.get("/api/poetry/daily")
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertEqual(data["status"], "success")
            self.assertEqual(data["date"], datetime.now().strftime("%Y-%m-%d"))
            self.assertEqual(data["poem"]["id"], expected["id"])

    def test_salon_thread_requires_admin_and_validates_poem_id(self):
        """/api/poetry/salon/thread 强制管理员登录并校验 poem_id 存在"""
        with self.app.test_client() as client:
            unauth_json = client.get("/api/poetry/salon/thread?poem_id=poem_01", headers={"Accept": "application/json"})
            self.assertEqual(unauth_json.status_code, 401)
            unauth_browser = client.get("/api/poetry/salon/thread?poem_id=poem_01")
            self.assertEqual(unauth_browser.status_code, 302)

            self._login_admin(client)
            res_missing = client.get("/api/poetry/salon/thread?poem_id=poem_not_exist_999")
            self.assertEqual(res_missing.status_code, 404)

    def test_salon_thread_proxies_upstream_and_defaults_to_today_poem(self):
        """/api/poetry/salon/thread 缺省 poem_id 取今日诗并透传上游 JSON"""
        today_id = self.test_manager.get_daily_poem()["id"]
        captured_urls = []

        class _FakeResp:
            def __init__(self, payload):
                self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

            def read(self):
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=None):
            captured_urls.append((req.full_url, timeout))
            return _FakeResp({
                "status": "success",
                "poem_id": today_id,
                "messages": [{"role": "assistant", "content": "今夜宜煮雪烹茶。", "timestamp": "2026-11-13T20:30:00"}],
                "memory_count": 3,
            })

        with self.app.test_client() as client:
            self._login_admin(client)
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                res = client.get("/api/poetry/salon/thread")
                self.assertEqual(res.status_code, 200)
                data = res.get_json()
                self.assertEqual(data["poem_id"], today_id)
                self.assertEqual(data["memory_count"], 3)
                self.assertEqual(len(data["messages"]), 1)
                self.assertIn(f"/salon/thread?poem_id={today_id}", captured_urls[0][0])
                self.assertEqual(captured_urls[0][1], 10)

    def test_salon_thread_graceful_degradation_when_upstream_offline(self):
        """上游离线时 /api/poetry/salon/thread 优雅降级返回 HTTP 200 与空线程"""
        with self.app.test_client() as client:
            self._login_admin(client)
            with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("Connection refused")):
                res = client.get("/api/poetry/salon/thread?poem_id=poem_01")
                self.assertEqual(res.status_code, 200)
                data = res.get_json()
                self.assertEqual(data["status"], "success")
                self.assertEqual(data["poem_id"], "poem_01")
                self.assertEqual(data["messages"], [])
                self.assertEqual(data["memory_count"], 0)
                self.assertTrue(data["upstream_offline"])

    def test_salon_chat_requires_admin_csrf_and_validates_payload(self):
        """POST /api/poetry/salon/chat 校验管理员权限、CSRF、poem_id、mode 与 message"""
        with self.app.test_client() as client:
            unauth = client.post("/api/poetry/salon/chat", json={"poem_id": "poem_01", "message": "好词"})
            self.assertEqual(unauth.status_code, 401)

            self._login_admin(client, csrf_token="salon_csrf_123")
            no_csrf = client.post("/api/poetry/salon/chat", json={"poem_id": "poem_01", "message": "好词"})
            self.assertEqual(no_csrf.status_code, 403)

            headers = {"X-CSRF-Token": "salon_csrf_123"}
            bad_poem = client.post("/api/poetry/salon/chat", headers=headers, json={"poem_id": "poem_404", "message": "好词"})
            self.assertEqual(bad_poem.status_code, 404)

            bad_mode = client.post("/api/poetry/salon/chat", headers=headers, json={"poem_id": "poem_01", "mode": "bad"})
            self.assertEqual(bad_mode.status_code, 400)

            empty_msg = client.post("/api/poetry/salon/chat", headers=headers, json={"poem_id": "poem_01", "message": "   "})
            self.assertEqual(empty_msg.status_code, 400)

            too_long = client.post("/api/poetry/salon/chat", headers=headers, json={"poem_id": "poem_01", "message": "字" * 2001})
            self.assertEqual(too_long.status_code, 400)

    def test_salon_chat_proxies_opening_chat_and_handles_offline_502(self):
        """POST /api/poetry/salon/chat 正确转发 opening/chat 并附带管理员偏好，上游离线返回 502"""
        self.test_manager.record_poem_like("poem_01", "like")
        self.test_manager.record_excerpt_like("poem_01", "浅酒欲邀谁劝，深情惟有君知。", "like")
        captured = []

        class _FakeResp:
            def __init__(self, payload):
                self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

            def read(self):
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            captured.append((req.full_url, timeout, body))
            return _FakeResp({
                "status": "success",
                "poem_id": body["poem"]["id"],
                "messages": [{"role": "assistant", "content": "小山词最善以淡语写深情。"}],
                "memory_count": 2,
            })

        with self.app.test_client() as client:
            self._login_admin(client, csrf_token="salon_csrf_abc")
            headers = {"X-CSRF-Token": "salon_csrf_abc"}

            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                res_open = client.post(
                    "/api/poetry/salon/chat",
                    headers=headers,
                    json={"poem_id": "poem_01", "mode": "opening"}
                )
                self.assertEqual(res_open.status_code, 200)
                self.assertEqual(res_open.get_json()["memory_count"], 2)

                res_chat = client.post(
                    "/api/poetry/salon/chat",
                    headers=headers,
                    json={"poem_id": "poem_01", "mode": "chat", "message": "我也极喜欢柳垂江上影一句"}
                )
                self.assertEqual(res_chat.status_code, 200)

            self.assertEqual(len(captured), 2)
            open_url, open_to, open_body = captured[0]
            self.assertTrue(open_url.endswith("/salon/evening_opening"))
            self.assertEqual(open_to, 120)
            self.assertEqual(open_body["poem"]["id"], "poem_01")
            self.assertIn("poem_01", open_body["liked_poem_ids"])
            self.assertEqual(len(open_body["liked_excerpts"]), 1)
            self.assertFalse(open_body["force"])
            self.assertFalse(open_body["is_scheduled_2030"])

            chat_url, chat_to, chat_body = captured[1]
            self.assertTrue(chat_url.endswith("/salon/chat"))
            self.assertEqual(chat_to, 120)
            self.assertEqual(chat_body["message"], "我也极喜欢柳垂江上影一句")
            self.assertIn("清丽婉约", chat_body["tag_weights"])

            with patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
                res_err = client.post(
                    "/api/poetry/salon/chat",
                    headers=headers,
                    json={"poem_id": "poem_01", "mode": "chat", "message": "还在吗"}
                )
                self.assertEqual(res_err.status_code, 502)
                err_data = res_err.get_json()
                self.assertEqual(err_data["status"], "error")
                self.assertEqual(err_data["message"], "诗斋茶炉暂未生火，请稍后再试")

    def test_salon_chat_async_flag_and_thread_job_id_passthrough(self):
        """async=True 时转发 async=True 且 /salon/thread 透传 job_id 与 pending 状态字段"""
        captured = []

        class _FakeResp:
            def __init__(self, payload):
                self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

            def read(self):
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=None):
            if req.get_method() == "POST":
                body = json.loads(req.data.decode("utf-8"))
                captured.append(("POST", req.full_url, timeout, body))
                return _FakeResp({
                    "status": "accepted",
                    "pending": True,
                    "job_id": "job_async_99",
                    "poem_id": body["poem"]["id"],
                    "messages": [{"role": "user", "content": body.get("message", "")}] if body.get("message") else [],
                    "memory_count": 4,
                })
            captured.append(("GET", req.full_url, timeout, None))
            return _FakeResp({
                "status": "success",
                "poem_id": "poem_01",
                "messages": [{"role": "assistant", "content": "夜茶已成"}],
                "memory_count": 4,
                "pending": False,
                "job_id": "job_async_99",
                "job_status": "done",
                "error_message": "",
            })

        with self.app.test_client() as client:
            self._login_admin(client, csrf_token="salon_async_csrf")
            headers = {"X-CSRF-Token": "salon_async_csrf"}

            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                res_chat = client.post(
                    "/api/poetry/salon/chat",
                    headers=headers,
                    json={"poem_id": "poem_01", "mode": "chat", "message": "细品这句", "async": True},
                )
                self.assertEqual(res_chat.status_code, 200)
                chat_data = res_chat.get_json()
                self.assertEqual(chat_data["status"], "accepted")
                self.assertTrue(chat_data["pending"])
                self.assertEqual(chat_data["job_id"], "job_async_99")

                res_open = client.post(
                    "/api/poetry/salon/chat",
                    headers=headers,
                    json={"poem_id": "poem_01", "mode": "opening", "async": True},
                )
                self.assertEqual(res_open.status_code, 200)
                self.assertTrue(res_open.get_json()["pending"])

                res_sync = client.post(
                    "/api/poetry/salon/chat",
                    headers=headers,
                    json={"poem_id": "poem_01", "mode": "chat", "message": "同步请求"},
                )
                self.assertEqual(res_sync.status_code, 200)

                res_thread = client.get("/api/poetry/salon/thread?poem_id=poem_01&job_id=job_async_99")
                self.assertEqual(res_thread.status_code, 200)
                thread_data = res_thread.get_json()
                self.assertFalse(thread_data["pending"])
                self.assertEqual(thread_data["job_id"], "job_async_99")
                self.assertEqual(thread_data["job_status"], "done")
                self.assertEqual(thread_data["error_message"], "")

        self.assertEqual(captured[0][2], 120)
        self.assertTrue(captured[0][3].get("async"))
        self.assertTrue(captured[1][3].get("async"))
        self.assertNotIn("async", captured[2][3])
        self.assertIn("job_id=job_async_99", captured[3][1])

    def test_get_api_poetry_dataset_returns_json(self):
        """GET /api/poetry/dataset 返回 200 与 365 首数据"""
        with self.app.test_client() as client:
            res = client.get("/api/poetry/dataset")
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertEqual(data["status"], "success")
            self.assertEqual(data["total"], 365)
            self.assertEqual(len(data["poems"]), 365)
            self.assertIn("tags", data)

    def test_get_api_poetry_user_preferences_returns_json(self):
        """GET /api/poetry/user_preferences 返回初始偏好结构"""
        with self.app.test_client() as client:
            res = client.get("/api/poetry/user_preferences")
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertEqual(data["status"], "success")
            self.assertEqual(data["liked_poem_ids"], [])
            self.assertEqual(data["liked_excerpts"], [])

    def test_get_api_poetry_preferences_alias_returns_json(self):
        """GET /api/poetry/preferences 路由别名能够正常返回"""
        with self.app.test_client() as client:
            res = client.get("/api/poetry/preferences")
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertEqual(data["status"], "success")

    def test_post_poetry_like_route(self):
        """POST /api/poetry/like 正确处理点赞请求"""
        with self.app.test_client() as client:
            res = client.post(
                "/api/poetry/like",
                json={"poem_id": "poem_01", "action": "like"}
            )
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertTrue(data["liked"])
            self.assertIn("updated_tag_weights", data)

    def test_post_poetry_like_invalid_poem_id_returns_404(self):
        """POST /api/poetry/like 诗词 ID 不存在返回 404"""
        with self.app.test_client() as client:
            res = client.post(
                "/api/poetry/like",
                json={"poem_id": "poem_not_exist_999", "action": "like"}
            )
            self.assertEqual(res.status_code, 404)

    def test_post_poetry_like_invalid_action_returns_400(self):
        """POST /api/poetry/like action 不合法返回 400"""
        with self.app.test_client() as client:
            res = client.post(
                "/api/poetry/like",
                json={"poem_id": "poem_01", "action": "unknown_action"}
            )
            self.assertEqual(res.status_code, 400)

    def test_post_poetry_excerpt_like_route(self):
        """POST /api/poetry/excerpt_like 正确圈点词句"""
        with self.app.test_client() as client:
            res = client.post(
                "/api/poetry/excerpt_like",
                json={"poem_id": "poem_01", "text": "柳垂江上影，梅谢雪中枝。", "action": "like"}
            )
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertTrue(data["liked"])
            self.assertEqual(data["excerpt"]["text"], "柳垂江上影，梅谢雪中枝。")

    def test_post_poetry_excerpt_like_invalid_text_returns_400(self):
        """POST /api/poetry/excerpt_like 圈点无关词句返回 400"""
        with self.app.test_client() as client:
            res = client.post(
                "/api/poetry/excerpt_like",
                json={"poem_id": "poem_01", "text": "这是完全不相关的乱写句子", "action": "like"}
            )
            self.assertEqual(res.status_code, 400)

    def test_post_poetry_excerpt_like_invalid_poem_returns_404(self):
        """POST /api/poetry/excerpt_like 诗词不存在返回 404"""
        with self.app.test_client() as client:
            res = client.post(
                "/api/poetry/excerpt_like",
                json={"poem_id": "poem_xyz", "text": "某句", "action": "like"}
            )
            self.assertEqual(res.status_code, 404)

    def test_post_poetry_interaction_route(self):
        """POST /api/poetry/interaction 正确记录翻卡流水且支持 dwell 有效停留、参数校验与访客隔离"""
        with self.app.test_client() as client:
            res = client.post(
                "/api/poetry/interaction",
                json={"poem_id": "poem_01", "action": "flip"}
            )
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertTrue(data["recorded"])
            self.assertEqual(data["action"], "flip")
            self.assertFalse(data["counted_as_seen"])
            self.assertEqual(data["seen_counts"], {})

            # 有效停留 action="dwell" 正常落盘并计数
            res_dwell = client.post(
                "/api/poetry/interaction",
                json={
                    "poem_id": "poem_01",
                    "action": "dwell",
                    "details": {"dwell_seconds": 5, "source": "poetry_hall"}
                }
            )
            self.assertEqual(res_dwell.status_code, 200)
            dwell_data = res_dwell.get_json()
            self.assertTrue(dwell_data["persisted"])
            self.assertTrue(dwell_data["counted_as_seen"])
            self.assertFalse(dwell_data["already_counted_today"])
            self.assertEqual(dwell_data["seen_counts"], {"poem_01": 1})

            # 非法 details 类型返回 400
            res_bad_details = client.post(
                "/api/poetry/interaction",
                json={"poem_id": "poem_01", "action": "dwell", "details": ["invalid"]}
            )
            self.assertEqual(res_bad_details.status_code, 400)

        # 未登录且关闭匿名写入时返回 guest_local 不落盘
        self.app.config["POETRY_ALLOW_ANONYMOUS_WRITE"] = False
        with self.app.test_client() as guest_client:
            res_guest = guest_client.post(
                "/api/poetry/interaction",
                json={
                    "poem_id": "poem_02",
                    "action": "dwell",
                    "details": {"dwell_seconds": 6, "source": "poetry_hall"}
                }
            )
            self.assertEqual(res_guest.status_code, 200)
            guest_data = res_guest.get_json()
            self.assertEqual(guest_data["status"], "guest_local")
            self.assertFalse(guest_data["persisted"])
            self.assertNotIn("poem_02", self.test_manager.get_user_preferences()["seen_counts"])

    def test_post_poetry_interaction_invalid_action_returns_400(self):
        """POST /api/poetry/interaction action 不合法返回 400"""
        with self.app.test_client() as client:
            res = client.post(
                "/api/poetry/interaction",
                json={"poem_id": "poem_01", "action": "fly_to_moon"}
            )
            self.assertEqual(res.status_code, 400)

    def test_post_non_json_body_returns_400(self):
        """POST 非 JSON 请求体返回 400"""
        with self.app.test_client() as client:
            res = client.post(
                "/api/poetry/like",
                data="not json string",
                content_type="text/plain"
            )
            self.assertEqual(res.status_code, 400)

    def test_post_poetry_excerpt_like_pure_punctuation_returns_400(self):
        """POST /api/poetry/excerpt_like 提交纯标点符号返回 400 与明确提示语"""
        with self.app.test_client() as client:
            for punct in ["，", "。", "！", "、", "，。！？", " , . : ; "]:
                with self.subTest(punct=punct):
                    res = client.post(
                        "/api/poetry/excerpt_like",
                        json={"poem_id": "poem_01", "text": punct, "action": "like"}
                    )
                    self.assertEqual(res.status_code, 400)
                    data = res.get_json()
                    self.assertEqual(data["status"], "error")
                    self.assertEqual(data["message"], "圈点词句不能仅包含标点符号或空白")

    def test_post_poetry_excerpt_like_pure_whitespace_returns_400(self):
        """POST /api/poetry/excerpt_like 提交纯空白返回 400 与内容不能为空提示"""
        with self.app.test_client() as client:
            res = client.post(
                "/api/poetry/excerpt_like",
                json={"poem_id": "poem_01", "text": "   ", "action": "like"}
            )
            self.assertEqual(res.status_code, 400)
            data = res.get_json()
            self.assertEqual(data["status"], "error")
            self.assertIn("不能为空", data["message"])

    def test_post_poetry_excerpt_like_with_quotes_and_normalization_succeeds(self):
        """POST /api/poetry/excerpt_like 提交带引号的诗句能够正常圈点加权"""
        with self.app.test_client() as client:
            res = client.post(
                "/api/poetry/excerpt_like",
                json={"poem_id": "poem_01", "text": "“柳垂江上影”", "action": "like"}
            )
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertTrue(data["liked"])
            self.assertIn("清丽婉约", data["updated_tag_weights"])


class TestPoetryCSRFProtection(unittest.TestCase):
    """维度 7：诗词接口 CSRF 防护与 Token 校验安全性测试"""

    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.temp_dir = tempfile.TemporaryDirectory()
        self.test_user_data_path = Path(self.temp_dir.name) / "test_user_data.json"
        self.test_manager = PoetryManager(
            poems_path=str(REAL_POEMS_PATH),
            user_data_path=str(self.test_user_data_path)
        )
        self.patcher = patch("app.routes.get_poetry_manager", return_value=self.test_manager)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.temp_dir.cleanup()

    def test_post_like_valid_session_valid_header_passes_200(self):
        """携带有效 Session 与有效 X-CSRF-Token 能够正常通过 (200)"""
        with self.app.test_client() as client:
            with client.session_transaction() as sess:
                sess[CSRF_SESSION_KEY] = "token_valid_123"
            res = client.post(
                "/api/poetry/like",
                headers={"X-CSRF-Token": "token_valid_123"},
                json={"poem_id": "poem_01", "action": "like"}
            )
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertTrue(data.get("liked"))

    def test_post_like_valid_session_missing_header_rejected_403(self):
        """携带有效 Session 但缺失 CSRF Header/Form 时严格拒绝 (403)"""
        with self.app.test_client() as client:
            with client.session_transaction() as sess:
                sess[CSRF_SESSION_KEY] = "token_valid_123"
            res = client.post(
                "/api/poetry/like",
                json={"poem_id": "poem_01", "action": "like"}
            )
            self.assertEqual(res.status_code, 403)

    def test_post_like_valid_session_forged_header_rejected_403(self):
        """携带有效 Session 但传入伪造 CSRF Token 时严格拒绝 (403)"""
        with self.app.test_client() as client:
            with client.session_transaction() as sess:
                sess[CSRF_SESSION_KEY] = "token_valid_123"
            res = client.post(
                "/api/poetry/like",
                headers={"X-CSRF-Token": "token_forged_999"},
                json={"poem_id": "poem_01", "action": "like"}
            )
            self.assertEqual(res.status_code, 403)

    def test_post_like_valid_session_empty_header_rejected_403(self):
        """携带有效 Session 但传入空字符串 Token 时严格拒绝 (403)"""
        with self.app.test_client() as client:
            with client.session_transaction() as sess:
                sess[CSRF_SESSION_KEY] = "token_valid_123"
            res = client.post(
                "/api/poetry/like",
                headers={"X-CSRF-Token": ""},
                json={"poem_id": "poem_01", "action": "like"}
            )
            self.assertEqual(res.status_code, 403)

    def test_post_like_valid_session_xc_csrf_token_header_passes_200(self):
        """支持 X-CSRFToken 请求头形式 (200)"""
        with self.app.test_client() as client:
            with client.session_transaction() as sess:
                sess[CSRF_SESSION_KEY] = "token_valid_xc"
            res = client.post(
                "/api/poetry/like",
                headers={"X-CSRFToken": "token_valid_xc"},
                json={"poem_id": "poem_01", "action": "like"}
            )
            self.assertEqual(res.status_code, 200)

    def test_post_excerpt_like_csrf_enforcement(self):
        """词句圈点接口对有效、缺失、伪造 Token 的完整安全校验"""
        with self.app.test_client() as client:
            with client.session_transaction() as sess:
                sess[CSRF_SESSION_KEY] = "token_valid_123"

            res_valid = client.post(
                "/api/poetry/excerpt_like",
                headers={"X-CSRF-Token": "token_valid_123"},
                json={"poem_id": "poem_01", "text": "柳垂江上影，梅谢雪中枝。", "action": "like"}
            )
            self.assertEqual(res_valid.status_code, 200)

            res_missing = client.post(
                "/api/poetry/excerpt_like",
                json={"poem_id": "poem_01", "text": "柳垂江上影，梅谢雪中枝。", "action": "like"}
            )
            self.assertEqual(res_missing.status_code, 403)

            res_forged = client.post(
                "/api/poetry/excerpt_like",
                headers={"X-CSRF-Token": "token_forged_999"},
                json={"poem_id": "poem_01", "text": "柳垂江上影，梅谢雪中枝。", "action": "like"}
            )
            self.assertEqual(res_forged.status_code, 403)

    def test_post_interaction_csrf_enforcement(self):
        """翻卡交互流水接口对有效、缺失、伪造 Token 的完整安全校验"""
        with self.app.test_client() as client:
            with client.session_transaction() as sess:
                sess[CSRF_SESSION_KEY] = "token_valid_123"

            res_valid = client.post(
                "/api/poetry/interaction",
                headers={"X-CSRF-Token": "token_valid_123"},
                json={"poem_id": "poem_01", "action": "flip"}
            )
            self.assertEqual(res_valid.status_code, 200)

            res_missing = client.post(
                "/api/poetry/interaction",
                json={"poem_id": "poem_01", "action": "flip"}
            )
            self.assertEqual(res_missing.status_code, 403)

            res_forged = client.post(
                "/api/poetry/interaction",
                headers={"X-CSRF-Token": "token_forged_999"},
                json={"poem_id": "poem_01", "action": "flip"}
            )
            self.assertEqual(res_forged.status_code, 403)

    def test_post_routes_without_session_allow_headless_requests(self):
        """无 Session 状态下的纯 API 请求允许直接放行"""
        with self.app.test_client() as client:
            res = client.post(
                "/api/poetry/like",
                json={"poem_id": "poem_01", "action": "like"}
            )
            self.assertEqual(res.status_code, 200)


class TestPoetryConcurrencyAndErrorIsolation(unittest.TestCase):
    """维度 8：并发读写争用、退避重试与假性损坏防御测试"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.user_data_path = Path(self.temp_dir.name) / "poetry_user_data.json"
        self.lock_path = Path(self.temp_dir.name) / "poetry_user_data.json.lock"
        self.manager = PoetryManager(
            poems_path=str(REAL_POEMS_PATH),
            user_data_path=str(self.user_data_path),
            lock_path=str(self.lock_path)
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_transient_os_error_never_creates_corrupt_backup(self):
        """[关键防御] 遭遇暂态 PermissionError 时，原文件必须完好保留，严禁误挪为 .corrupt"""
        initial_data = {
            "version": 1,
            "liked_poem_ids": ["poem_01", "poem_02"],
            "liked_excerpts": [],
            "tag_weights": {"清丽婉约": 4.0},
            "interaction_history": []
        }
        save_user_data(initial_data, user_data_path=str(self.user_data_path))
        self.assertTrue(self.user_data_path.exists())

        orig_open = open
        def mock_open_err(*args, **kwargs):
            if str(args[0]) == str(self.user_data_path) and "r" in args[1]:
                raise PermissionError(13, "Permission denied (simulated lock conflict)")
            return orig_open(*args, **kwargs)

        with patch("builtins.open", side_effect=mock_open_err):
            data = load_user_data(str(self.user_data_path))
            self.assertEqual(data["liked_poem_ids"], [])

        self.assertTrue(self.user_data_path.exists(), "原健康数据文件被意外移走！")
        corrupt_files = list(Path(self.temp_dir.name).glob("*.corrupt.*"))
        self.assertEqual(len(corrupt_files), 0, "不应生成任何 .corrupt 备份文件")

        recovered = load_user_data(str(self.user_data_path))
        self.assertEqual(recovered["liked_poem_ids"], ["poem_01", "poem_02"])
        self.assertEqual(recovered["tag_weights"]["清丽婉约"], 4.0)

    def test_real_json_decode_error_still_moves_to_corrupt(self):
        """真正的 JSON 反序列化损坏时，仍应安全隔离为 .corrupt.<timestamp> 并返回空结构"""
        with open(self.user_data_path, "w", encoding="utf-8") as f:
            f.write("<<< INVALID BROKEN JSON DATA >>>")

        data = load_user_data(str(self.user_data_path))
        self.assertEqual(data["liked_poem_ids"], [])

        corrupt_files = list(Path(self.temp_dir.name).glob("*.corrupt.*"))
        self.assertEqual(len(corrupt_files), 1, "真正损坏的 JSON 文件应该被重命名备份")

    def test_os_replace_backoff_retry_succeeds_after_transient_failure(self):
        """验证 save_user_data 在前两次遇到 Windows 句柄冲突后，通过重试退避最终成功落盘"""
        calls = {"count": 0}
        orig_replace = os.replace

        def flaky_replace(src, dst):
            if "poetry_user_data.json" in dst and calls["count"] < 2:
                calls["count"] += 1
                raise PermissionError(5, "拒绝访问 (Simulated Windows lock)")
            return orig_replace(src, dst)

        data = {
            "version": 1,
            "liked_poem_ids": ["poem_05"],
            "liked_excerpts": [],
            "tag_weights": {},
            "interaction_history": []
        }
        with patch("os.replace", side_effect=flaky_replace):
            save_user_data(data, user_data_path=str(self.user_data_path))

        self.assertEqual(calls["count"], 2)
        saved = load_user_data(str(self.user_data_path))
        self.assertEqual(saved["liked_poem_ids"], ["poem_05"])

    def test_concurrent_reader_writer_contention_no_permission_error(self):
        """高频并发读写争用下，系统无崩溃且无 PermissionError 抛出"""
        all_poems = self.manager.get_all_poems()
        self.manager.record_poem_like("poem_01", "like")

        stop_event = threading.Event()
        reader_errors = []
        writer_errors = []

        def reader_worker():
            while not stop_event.is_set():
                try:
                    prefs = self.manager.get_user_preferences()
                    probs = self.manager.compute_recommendation_probabilities()
                    self.assertGreater(len(probs), 0)
                except Exception as e:
                    reader_errors.append(e)
                time.sleep(0.005)

        def writer_worker():
            for i in range(15):
                try:
                    p = all_poems[i % len(all_poems)]
                    action = "like" if i % 2 == 0 else "unlike"
                    self.manager.record_poem_like(p["id"], action)
                except Exception as e:
                    writer_errors.append(e)
                time.sleep(0.005)

        r_threads = [threading.Thread(target=reader_worker) for _ in range(4)]
        w_threads = [threading.Thread(target=writer_worker) for _ in range(2)]

        for t in r_threads + w_threads:
            t.start()

        for t in w_threads:
            t.join()

        stop_event.set()
        for t in r_threads:
            t.join(timeout=1.0)

        self.assertEqual(len(writer_errors), 0, f"写入线程发生错误: {writer_errors}")
        self.assertEqual(len(reader_errors), 0, f"读取线程发生错误: {reader_errors}")


class TestPoetryTemplateAndIntegration(unittest.TestCase):
    """维度 6：诗词前台模板渲染、组件嵌入及 CSRF 交互集成测试"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.user_data_path = Path(self.temp_dir.name) / "poetry_user_data.json"
        self.lock_path = Path(self.temp_dir.name) / ".poetry_user_data.lock"

        self.env_patch = patch.dict(os.environ, {
            "BLOG_USER_DATA_PATH": str(self.user_data_path),
            "BLOG_SECRET_KEY": "test-secret-key-poetry-template",
            "BLOG_ENV": "development",
        })
        self.env_patch.start()

        self.app = create_app()
        self.app.config["TESTING"] = True
        self.app.config["POETRY_ALLOW_ANONYMOUS_WRITE"] = True
        self.app.config["POETRY_USER_DATA_PATH"] = str(self.user_data_path)
        self.test_manager = PoetryManager(
            poems_path=str(REAL_POEMS_PATH),
            user_data_path=str(self.user_data_path),
            lock_path=str(self.lock_path),
        )
        self.manager_patcher = patch("app.routes.get_poetry_manager", return_value=self.test_manager)
        self.manager_patcher.start()
        self.client = self.app.test_client()

    def tearDown(self):
        self.manager_patcher.stop()
        self.env_patch.stop()
        self.temp_dir.cleanup()

    def test_daily_poem_selection_stability(self):
        """测试 get_daily_poem 同日稳定性、多种日期参数一致与连续有效停留后不重复推进"""
        daily_1 = get_daily_poem()
        daily_2 = get_daily_poem()
        self.assertIsNotNone(daily_1)
        self.assertEqual(daily_1["id"], daily_2["id"])
        self.assertIn("title", daily_1)
        self.assertIn("author", daily_1)
        self.assertIn("content", daily_1)
        self.assertIn("highlight", daily_1)
        self.assertIn("tags", daily_1)

        # date / datetime / YYYY-MM-DD 三种格式一致
        d_obj = date(2026, 11, 13)
        dt_obj = datetime(2026, 11, 13, 20, 30, 0)
        self.assertEqual(
            self.test_manager.get_daily_poem(d_obj)["id"],
            self.test_manager.get_daily_poem(dt_obj)["id"],
        )
        self.assertEqual(
            self.test_manager.get_daily_poem(d_obj)["id"],
            self.test_manager.get_daily_poem("2026-11-13")["id"],
        )

        # 每天在诗斋停留满 5 秒时，连续 365 天 100% 零重复遍历全词库
        start = date(2026, 1, 1)
        drawn_ids = []
        for i in range(365):
            cur_day = start + timedelta(days=i)
            p = self.test_manager.get_daily_poem(cur_day)
            self.assertNotIn(p["id"], drawn_ids)
            drawn_ids.append(p["id"])
            self.test_manager.record_interaction(
                p["id"],
                "dwell",
                details={"dwell_seconds": 5, "source": "poetry_hall"},
                target_date=cur_day,
            )
        self.assertEqual(len(set(drawn_ids)), 365, "连续 365 天有效停留后每日一诗必须 100% 零重复")

    def test_poetry_hall_route_returns_200_and_renders_full_ui(self):
        """测试管理员访问 /poetry 诗斋大厅正常渲染无筛选栏、无换一阕、含静态题签与夜话小窗"""
        with self.client.session_transaction() as sess:
            sess[ADMIN_SESSION_KEY] = True

        response = self.client.get("/poetry")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)

        # 校验页面结构与标题
        self.assertIn("诗斋", html)
        self.assertIn("Poetry Archive", html)
        self.assertIn("poetry.css", html)
        self.assertIn("poetry.js", html)
        self.assertIn('name="csrf-token"', html)

        # 已移除筛选栏与换一阕按钮
        self.assertNotIn("poetry-filter-bar", html)
        self.assertNotIn("data-dim-toggle", html)
        self.assertNotIn("btnFilterAll", html)
        self.assertNotIn("btnSwitchPoem", html)

        # 保留静态意境标签与核心舞台
        self.assertIn("poetry-mini-tag is-static", html)
        self.assertIn("immersiveCardInner", html)
        self.assertIn("stageQuoteLines", html)
        self.assertIn("stageBackVerses", html)

        # 校验舞台双键操作栏
        self.assertIn("btnImmLike", html)
        self.assertIn("btnFlipCard", html)

        # 校验宣纸茶案风「诗斋夜话」小窗
        self.assertIn("poetrySalonPanel", html)
        self.assertIn("Evening Salon", html)
        self.assertIn("诗斋夜话", html)
        self.assertIn("salonMessagesList", html)
        self.assertIn("salonMemoryCount", html)
        self.assertIn("btnSalonAskOpening", html)
        self.assertIn("salonInput", html)
        self.assertIn("btnSalonSend", html)
        self.assertIn("btnBackToTodayPoem", html)

        # 校验私藏册页与切换标签
        self.assertIn("私藏册页", html)
        self.assertIn("tabExcerpts", html)
        self.assertIn("tabPoems", html)
        self.assertIn("notebookExcerptsList", html)

        # 校验划词圈点浮标
        self.assertIn("excerptPopover", html)
        self.assertIn("btnPopoverExcerptLike", html)

    def test_index_page_includes_sidebar_poetry_card_and_hides_hall_link_for_guest(self):
        """测试未登录首页侧边栏展示今日诗笺，不含换一阕与入诗斋入口"""
        fake_blogs = [
            {
                "title": "测试文章",
                "year": "2026",
                "month": "11",
                "html_title": "test-blog",
                "content": "测试正文",
                "date": "2026-11-12",
                "category": "随笔"
            }
        ]
        with patch("app.routes.dbHelper.get_recent_blogs", return_value=fake_blogs), \
             patch("app.routes.dbHelper.get_all_categories", return_value=[{"name": "随笔", "num": 1}]), \
             patch("app.routes.dbHelper.get_all_date", return_value=[{"year": "2026", "month": "11", "num": 1}]):
            response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)

        # 校验侧边栏卡片存在
        self.assertIn("sidebarPoetryCard", html)
        self.assertIn("今日诗笺", html)
        self.assertIn("sidebarCardInner", html)
        self.assertIn("sidebarQuoteLines", html)
        self.assertIn("sidebarAuthor", html)
        self.assertIn("sidebarLikeBtn", html)
        self.assertIn("sidebarFlipBtn", html)
        self.assertIn("poetry.css", html)
        self.assertIn("poetry.js", html)

        # 未登录访客看不到换一阕与入诗斋入口
        self.assertNotIn("sidebarSwitchBtn", html)
        self.assertNotIn("sidebarEnterHallLink", html)
        self.assertNotIn("入诗斋", html)
        self.assertNotIn('onclick="navigateToPoetry()"', html)

    def test_site_header_and_sidebar_show_poetry_entry_when_authenticated(self):
        """测试已登录管理员首页侧边栏含入诗斋链接，且书签菜单含诗斋入口"""
        fake_blogs = [
            {
                "title": "测试文章",
                "year": "2026",
                "month": "11",
                "html_title": "test-blog",
                "content": "测试正文",
                "date": "2026-11-12",
                "category": "随笔"
            }
        ]
        with self.client.session_transaction() as sess:
            sess[ADMIN_SESSION_KEY] = True

        with patch("app.routes.dbHelper.get_recent_blogs", return_value=fake_blogs), \
             patch("app.routes.dbHelper.get_all_categories", return_value=[{"name": "随笔", "num": 1}]), \
             patch("app.routes.dbHelper.get_all_date", return_value=[{"year": "2026", "month": "11", "num": 1}]):
            response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("sidebarEnterHallLink", html)
        self.assertIn("/poetry", html)
        self.assertIn("入诗斋", html)
        self.assertIn('onclick="navigateToPoetry()">诗斋</button>', html)
        self.assertNotIn("sidebarSwitchBtn", html)

    def test_csrf_token_propagation_in_poetry_post_requests(self):
        """测试诗词点赞与词句圈点 API 严格执行 CSRF 校验"""
        with self.client.session_transaction() as sess:
            sess[CSRF_SESSION_KEY] = "valid-csrf-token-12345"

        # 1. 无 CSRF Token 发起整篇点赞 -> 403 拒绝
        resp_no_csrf = self.client.post(
            "/api/poetry/like",
            json={"poem_id": "poem_01", "action": "like"}
        )
        self.assertEqual(resp_no_csrf.status_code, 403)

        # 2. 携带有效 CSRF Token 发起整篇点赞 -> 200 成功
        resp_with_csrf = self.client.post(
            "/api/poetry/like",
            headers={"X-CSRFToken": "valid-csrf-token-12345"},
            json={"poem_id": "poem_01", "action": "like"}
        )
        self.assertEqual(resp_with_csrf.status_code, 200)
        data = resp_with_csrf.get_json()
        self.assertEqual(data.get("status"), "success")
        self.assertTrue(data.get("liked"))

        # 3. 携带有效 CSRF Token 发起词句圈点 -> 200 成功
        resp_excerpt = self.client.post(
            "/api/poetry/excerpt_like",
            headers={"X-CSRFToken": "valid-csrf-token-12345"},
            json={
                "poem_id": "poem_01",
                "text": "东溪春近好同归",
                "action": "like"
            }
        )
        self.assertEqual(resp_excerpt.status_code, 200)
        excerpt_data = resp_excerpt.get_json()
        self.assertEqual(excerpt_data.get("status"), "success")
        self.assertTrue(excerpt_data.get("liked"))

    def test_guest_mode_does_not_persist_poetry_mutations(self):
        """未登录且未开启匿名写入时，诗词点赞/圈点仅返回 guest_local 且不落盘"""
        self.app.config["POETRY_ALLOW_ANONYMOUS_WRITE"] = False
        with self.app.test_client() as client:
            like_res = client.post(
                "/api/poetry/like",
                json={"poem_id": "poem_01", "action": "like"}
            )
            self.assertEqual(like_res.status_code, 200)
            like_data = like_res.get_json()
            self.assertEqual(like_data.get("status"), "guest_local")
            self.assertFalse(like_data.get("persisted"))
            self.assertFalse(like_data.get("authenticated"))

            pref_res = client.get("/api/poetry/preferences")
            self.assertEqual(pref_res.get_json().get("liked_poem_ids"), [])




class TestSeenDeduplicationAndDecay(unittest.TestCase):
    """维度 9：换一阕已读防重（未读优先）与二周目滑窗避重/频次指数降权测试"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.test_user_data_path = Path(self.temp_dir.name) / "poetry_user_data.json"
        self.manager = PoetryManager(
            poems_path=str(REAL_POEMS_PATH),
            user_data_path=str(self.test_user_data_path)
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_empty_user_data_and_preferences_include_seen_fields(self):
        """空数据与 get_user_preferences 均默认包含 seen_counts、recent_seen_ids、seen_dates 与 daily_selection"""
        prefs = self.manager.get_user_preferences()
        self.assertEqual(prefs["seen_counts"], {})
        self.assertEqual(prefs["recent_seen_ids"], [])
        self.assertEqual(prefs["seen_dates"], {})
        self.assertIsNone(prefs["daily_selection"])
        loaded = load_user_data(str(self.test_user_data_path))
        self.assertEqual(loaded["seen_counts"], {})
        self.assertEqual(loaded["recent_seen_ids"], [])
        self.assertEqual(loaded["seen_dates"], {})
        self.assertIsNone(loaded["daily_selection"])

    def test_legacy_migration_from_interaction_history(self):
        """旧版用户数据缺失 seen_counts 时仅迁移有效停留事件，已有 seen_counts（含 14 条线上数据或空字典）原样保留"""
        legacy_without_seen = {
            "version": 1,
            "liked_poem_ids": ["poem_01"],
            "liked_excerpts": [],
            "tag_weights": {"清丽婉约": 2.0},
            "interaction_history": [
                {"id": "1", "poem_id": "poem_01", "action": "view", "timestamp": "2026-11-12T00:00:00Z"},
                {"id": "2", "poem_id": "poem_02", "action": "switch", "timestamp": "2026-11-12T00:01:00Z"},
                {"id": "3", "poem_id": "poem_01", "action": "flip", "timestamp": "2026-11-12T00:02:00Z"},
                {"id": "4", "poem_id": "poem_03", "action": "like", "timestamp": "2026-11-12T00:03:00Z"},
                {"id": "5", "poem_id": "poem_04", "action": "dwell", "details": {"dwell_seconds": 3, "source": "poetry_hall"}, "timestamp": "2026-11-12T00:04:00Z"},
                {"id": "6", "poem_id": "poem_05", "action": "dwell", "details": {"dwell_seconds": 6, "source": "poetry_hall"}, "timestamp": "2026-11-12T00:05:00Z"},
                {"id": "7", "poem_id": "poem_06", "action": "view", "details": {"dwell_seconds": 5, "source": "poetry_hall"}, "timestamp": "2026-11-12T00:06:00Z"},
            ],
        }
        save_user_data(legacy_without_seen, user_data_path=str(self.test_user_data_path))
        loaded = load_user_data(str(self.test_user_data_path))
        self.assertEqual(loaded["seen_counts"], {"poem_05": 1, "poem_06": 1})
        self.assertEqual(loaded["recent_seen_ids"], ["poem_05", "poem_06"])
        self.assertNotIn("poem_01", loaded["seen_counts"])
        self.assertNotIn("poem_02", loaded["seen_counts"])
        self.assertNotIn("poem_04", loaded["seen_counts"])

        # 已有 14 条线上 seen_counts 时完整保留，不得误清空或二次迁移
        existing_14 = {f"poem_{i:02d}": 1 for i in range(1, 15)}
        with_existing = {
            "version": 1,
            "liked_poem_ids": [],
            "liked_excerpts": [],
            "tag_weights": {},
            "seen_counts": dict(existing_14),
            "recent_seen_ids": list(existing_14.keys()),
            "interaction_history": [
                {"id": "8", "poem_id": "poem_99", "action": "dwell", "details": {"dwell_seconds": 10, "source": "poetry_hall"}}
            ],
        }
        save_user_data(with_existing, user_data_path=str(self.test_user_data_path))
        loaded_14 = load_user_data(str(self.test_user_data_path))
        self.assertEqual(loaded_14["seen_counts"], existing_14)
        self.assertEqual(len(loaded_14["seen_counts"]), 14)

        # 已有空 seen_counts: {} 时也不再触发历史迁移
        with_empty_key = {
            "version": 1,
            "liked_poem_ids": [],
            "liked_excerpts": [],
            "tag_weights": {},
            "seen_counts": {},
            "recent_seen_ids": [],
            "interaction_history": [
                {"id": "9", "poem_id": "poem_05", "action": "dwell", "details": {"dwell_seconds": 10, "source": "poetry_hall"}}
            ],
        }
        save_user_data(with_empty_key, user_data_path=str(self.test_user_data_path))
        loaded_empty = load_user_data(str(self.test_user_data_path))
        self.assertEqual(loaded_empty["seen_counts"], {})

    def test_effective_dwell_threshold_and_source_filtering(self):
        """有效停留门槛与来源校验：不足5秒/非诗斋来源/flip/裸view/switch均不更新seen_counts"""
        probs_before = self.manager.compute_recommendation_probabilities()

        # 1. dwell_seconds=4 (<5s) 不降权
        res_short = self.manager.record_interaction(
            "poem_01", "dwell", details={"dwell_seconds": 4, "source": "poetry_hall"}
        )
        self.assertFalse(res_short["counted_as_seen"])
        self.assertFalse(res_short["already_counted_today"])
        self.assertEqual(res_short["seen_counts"], {})
        self.assertEqual(self.manager.compute_recommendation_probabilities()["poem_01"], probs_before["poem_01"])

        # 2. source="sidebar" 不降权
        res_sidebar = self.manager.record_interaction(
            "poem_01", "dwell", details={"dwell_seconds": 5, "source": "sidebar"}
        )
        self.assertFalse(res_sidebar["counted_as_seen"])
        self.assertEqual(res_sidebar["seen_counts"], {})

        # 3. flip / 裸 view / switch 不降权
        for act in ("flip", "view", "switch"):
            r = self.manager.record_interaction("poem_01", act)
            self.assertFalse(r["counted_as_seen"])
            self.assertEqual(r["seen_counts"], {})

        # 4. dwell_seconds=5 + source="poetry_hall" 有效记已读并立刻在未读优先池置0
        res_ok = self.manager.record_interaction(
            "poem_01", "dwell", details={"dwell_seconds": 5, "source": "poetry_hall"}
        )
        self.assertTrue(res_ok["counted_as_seen"])
        self.assertFalse(res_ok["already_counted_today"])
        self.assertEqual(res_ok["seen_counts"], {"poem_01": 1})
        self.assertEqual(res_ok["recent_seen_ids"], ["poem_01"])
        self.assertIn("poem_01", res_ok["seen_dates"])
        self.assertEqual(self.manager.compute_recommendation_probabilities()["poem_01"], 0.0)

    def test_same_day_idempotent_dedup_and_cross_day_increment(self):
        """同一自然日内多次有效停留仅记 1 次；跨天后再次停留才继续累加"""
        d1 = date(2026, 11, 24)
        d2 = date(2026, 11, 25)

        r1 = self.manager.record_interaction(
            "poem_01", "dwell", details={"dwell_seconds": 5, "source": "poetry_hall"}, target_date=d1
        )
        self.assertTrue(r1["counted_as_seen"])
        self.assertFalse(r1["already_counted_today"])
        self.assertEqual(r1["seen_counts"], {"poem_01": 1})
        self.assertEqual(r1["seen_dates"], {"poem_01": "2026-11-24"})

        # 同一天重复上报，不重复递增
        r2 = self.manager.record_interaction(
            "poem_01", "dwell", details={"dwell_seconds": 12, "source": "poetry_hall"}, target_date=d1
        )
        self.assertFalse(r2["counted_as_seen"])
        self.assertTrue(r2["already_counted_today"])
        self.assertEqual(r2["seen_counts"], {"poem_01": 1})

        # 跨天后再次停留满 5 秒才再 +1
        r3 = self.manager.record_interaction(
            "poem_01", "dwell", details={"dwell_seconds": 6, "source": "poetry_hall"}, target_date=d2
        )
        self.assertTrue(r3["counted_as_seen"])
        self.assertFalse(r3["already_counted_today"])
        self.assertEqual(r3["seen_counts"], {"poem_01": 2})
        self.assertEqual(r3["seen_dates"], {"poem_01": "2026-11-25"})

    def test_daily_poem_locked_within_same_day_even_after_dwell_or_like(self):
        """同一天内先获取每日一诗后，无论进诗斋满5秒降权还是点赞改权重，当天均锁定同一首不闪跳"""
        # 首次无用户文件时，先只读获取
        p_init = self.manager.get_daily_poem()
        self.assertIsNotNone(p_init)
        self.assertFalse(self.test_user_data_path.exists(), "无用户数据文件时只读 get_daily_poem 不应创建脏文件")

        # 进诗斋满 5 秒将该诗降权 -> record_interaction 会先基于修改前状态锁定当天 daily_selection
        self.manager.record_interaction(
            p_init["id"], "dwell", details={"dwell_seconds": 5, "source": "poetry_hall"}
        )
        p_after_dwell = self.manager.get_daily_poem()
        self.assertEqual(p_after_dwell["id"], p_init["id"], "当天满5秒降权后当天刷新仍需锁定同一首")

        # 点赞其他风格诗改变标签权重 -> 当天依然锁定同一首
        other_poem = next(
            p for p in self.manager.get_all_poems()
            if p["id"] != p_init["id"] and p["tags"]["style"] != p_init["tags"]["style"]
        )
        self.manager.record_poem_like(other_poem["id"], "like")
        p_after_like = self.manager.get_daily_poem()
        self.assertEqual(p_after_like["id"], p_init["id"], "当天点赞改变权重后今日一诗依然锁定不变")

        prefs = self.manager.get_user_preferences()
        self.assertIsInstance(prefs["daily_selection"], dict)
        self.assertEqual(prefs["daily_selection"]["poem_id"], p_init["id"])

    def test_daily_poem_core_scenario_unvisited_retains_weight_visited_5s_decays(self):
        """核心场景：Day1 未看/不足5秒不降权；Day2 换新诗并看满5秒后，Day3+ 持续不再抽到已降权诗"""
        day1 = date(2026, 11, 24)
        day2 = date(2026, 11, 25)

        # Day 1：选出 poem_A，用户只停留 3 秒（未入有效已阅）
        with patch.object(self.manager, "_resolve_target_date", side_effect=lambda td=None: day1 if td is None else PoetryManager._resolve_target_date(td)):
            # 预先建立空用户文件以模拟线上已有持久化文件锁定
            save_user_data(
                self.manager.get_user_preferences() if False else {
                    "version": 1, "liked_poem_ids": [], "liked_excerpts": [],
                    "tag_weights": {}, "interaction_history": [],
                    "seen_counts": {}, "recent_seen_ids": [],
                    "seen_dates": {}, "daily_selection": None
                },
                user_data_path=str(self.test_user_data_path),
            )
            poem_a = self.manager.get_daily_poem()
            self.manager.record_interaction(
                poem_a["id"], "dwell", details={"dwell_seconds": 3, "source": "poetry_hall"}, target_date=day1
            )
            prefs_day1 = self.manager.get_user_preferences()
            self.assertNotIn(poem_a["id"], prefs_day1["seen_counts"])
            probs_day1 = self.manager.compute_recommendation_probabilities()
            self.assertGreater(probs_day1[poem_a["id"]], 0.0, "未满5秒时 poem_A 权重分毫不减")

        # Day 2：跨天必定换新诗 poem_B != poem_A，且 poem_A 在未读池保持原权重
        with patch.object(self.manager, "_resolve_target_date", side_effect=lambda td=None: day2 if td is None else PoetryManager._resolve_target_date(td)):
            poem_b = self.manager.get_daily_poem()
            self.assertNotEqual(poem_b["id"], poem_a["id"])
            probs_before_dwell = self.manager.compute_recommendation_probabilities()
            self.assertGreater(probs_before_dwell[poem_a["id"]], 0.0)

            # Day 2 进诗斋对 poem_B 停留满 5 秒
            self.manager.record_interaction(
                poem_b["id"], "dwell", details={"dwell_seconds": 5, "source": "poetry_hall"}, target_date=day2
            )
            prefs_day2 = self.manager.get_user_preferences()
            self.assertEqual(prefs_day2["seen_counts"].get(poem_b["id"]), 1)

        # Day 3 及之后多天连续推进都不会再抽到已降权的 poem_B
        for offset in range(1, 40):
            future_d = day2 + timedelta(days=offset)
            future_poem = self.manager.get_daily_poem(future_d)
            self.assertNotEqual(future_poem["id"], poem_b["id"], f"Day+{offset} 不应再抽到已满5秒降权的 poem_B")

    def test_daily_poem_preference_convergence_with_unseen_pool(self):
        """偏好收敛与未读结合：点赞清丽婉约风格后，跨天每日一诗明显偏向同风格的其他未读诗"""
        # 点赞多首清丽婉约诗词
        self.manager.record_poem_like("poem_01", "like")
        self.manager.record_poem_like("poem_02", "like")
        self.manager.record_poem_like("poem_05", "like")
        # 把这三首标记为已有效阅读，观察未读池中其他清丽婉约诗词的每日一诗命中率
        for pid in ("poem_01", "poem_02", "poem_05"):
            self.manager.record_interaction(
                pid, "dwell", details={"dwell_seconds": 6, "source": "poetry_hall"}
            )

        all_poems = self.manager.get_all_poems()
        qingli_unseen_count = sum(
            1 for p in all_poems
            if p["id"] not in ("poem_01", "poem_02", "poem_05") and p["tags"]["style"] == "清丽婉约"
        )
        baseline_ratio = qingli_unseen_count / (len(all_poems) - 3)

        hits = 0
        start = date(2027, 1, 1)
        samples = 60
        for i in range(samples):
            p = self.manager.get_daily_poem(start + timedelta(days=i))
            self.assertNotIn(p["id"], ("poem_01", "poem_02", "poem_05"))
            if p["tags"]["style"] == "清丽婉约":
                hits += 1

        self.assertGreater(hits / samples, baseline_ratio * 2.0, "每日一诗应显著向偏好风格的未读池聚拢")

    def test_record_interaction_updates_seen_counts_lru_and_200_cap(self):
        """record_interaction 仅针对有效 dwell 更新频次与 LRU 队列，并限制 200 上限"""
        res1 = self.manager.record_interaction(
            "poem_01", "dwell", details={"dwell_seconds": 5, "source": "poetry_hall"}, target_date=date(2026, 11, 20)
        )
        self.assertEqual(res1["seen_counts"], {"poem_01": 1})
        self.assertEqual(res1["recent_seen_ids"], ["poem_01"])

        res2 = self.manager.record_interaction(
            "poem_02", "dwell", details={"dwell_seconds": 7, "source": "poetry_hall"}, target_date=date(2026, 11, 21)
        )
        self.assertEqual(res2["seen_counts"], {"poem_01": 1, "poem_02": 1})

        res3 = self.manager.record_interaction(
            "poem_01", "dwell", details={"dwell_seconds": 5, "source": "poetry_hall"}, target_date=date(2026, 11, 22)
        )
        self.assertEqual(res3["seen_counts"], {"poem_01": 2, "poem_02": 1})
        self.assertEqual(res3["recent_seen_ids"], ["poem_02", "poem_01"])

        # 非有效停留动作（flip/switch/裸view/filter_tag）均不计入 seen_counts
        for act in ("filter_tag", "flip", "switch", "view"):
            res_non = self.manager.record_interaction("poem_03", act)
            self.assertNotIn("poem_03", res_non["seen_counts"])
            self.assertEqual(res_non["recent_seen_ids"], ["poem_02", "poem_01"])

        # 验证 recent_seen_ids 超过 200 截断头部
        for i in range(210):
            self.manager.record_interaction(
                f"dummy_{i}", "dwell", details={"dwell_seconds": 5, "source": "poetry_hall"}
            )
        prefs = self.manager.get_user_preferences()
        self.assertEqual(len(prefs["recent_seen_ids"]), 200)
        self.assertEqual(prefs["recent_seen_ids"][-1], "dummy_209")
        self.assertEqual(prefs["recent_seen_ids"][0], "dummy_10")

    def test_unseen_first_keeps_all_keys_and_zeroes_seen_poems(self):
        """存在未读诗词时，有效已读诗词概率为 0.0，键集合完整且未读概率总和为 1.0"""
        self.manager.record_interaction("poem_01", "dwell", details={"dwell_seconds": 5, "source": "poetry_hall"})
        self.manager.record_interaction("poem_05", "dwell", details={"dwell_seconds": 6, "source": "poetry_hall"})
        probs = self.manager.compute_recommendation_probabilities()
        self.assertEqual(len(probs), 365)
        self.assertAlmostEqual(sum(probs.values()), 1.0, places=6)
        self.assertEqual(probs["poem_01"], 0.0)
        self.assertEqual(probs["poem_05"], 0.0)
        for pid, prob in probs.items():
            if pid not in ("poem_01", "poem_05"):
                self.assertGreater(prob, 0.0)

    def test_50_consecutive_draws_zero_repeats_round1_and_window_decay_round2(self):
        """连续抽卡 375 次：前 365 首 100% 不重复遍历全池；第 366-375 次避开近期滑窗并按频次降权"""
        all_poems = self.manager.get_all_poems()
        self.assertEqual(len(all_poems), 365)

        start = date(2026, 1, 1)
        current = all_poems[0]
        self.manager.record_interaction(
            current["id"], "dwell", details={"dwell_seconds": 5, "source": "poetry_hall"}, target_date=start
        )
        drawn_ids = [current["id"]]

        for step in range(374):
            prefs_before = self.manager.get_user_preferences()
            recent_before = prefs_before["recent_seen_ids"]

            nxt = self.manager.pick_next_poem(excluded_ids=[current["id"]])
            self.assertIsNotNone(nxt)
            self.assertNotEqual(nxt["id"], current["id"])

            if len(drawn_ids) >= 365:
                candidates_in_pool = [p["id"] for p in all_poems if p["id"] != current["id"]]
                recent_in_pool = [pid for pid in recent_before if pid in set(candidates_in_pool)]
                k = min(len(recent_in_pool), (len(candidates_in_pool) - 1) // 2)
                forbidden_window = set(recent_in_pool[-k:]) if k > 0 else set()
                self.assertNotIn(
                    nxt["id"],
                    forbidden_window,
                    f"第 {len(drawn_ids) + 1} 次抽卡命中近期避重滑窗 {forbidden_window}"
                )

            self.manager.record_interaction(
                nxt["id"],
                "dwell",
                details={"dwell_seconds": 5, "source": "poetry_hall"},
                target_date=start + timedelta(days=step + 1),
            )
            current = nxt
            drawn_ids.append(nxt["id"])

        self.assertEqual(len(drawn_ids), 375)
        self.assertEqual(len(set(drawn_ids[:365])), 365, "前 365 首必须 100% 不重复遍历完整词池")

    def test_round2_frequency_exponential_decay_favors_liked_and_lower_seen(self):
        """二周目频次指数降权：已喜欢词 (0.55^c) 衰减慢于普通词 (0.25^c)，且高次数显著降权"""
        all_poems = self.manager.get_all_poems()
        # 构造全池均已浏览过的状态
        seen_counts = {p["id"]: 1 for p in all_poems}
        seen_counts["poem_04"] = 3  # 普通词看过 3 次
        # 让 poem_01 (liked) 和 poem_02 (unliked) 均处于滑窗外且同为 seen=2
        self.manager.record_poem_like("poem_01", "like")
        seen_counts["poem_01"] = 2
        seen_counts["poem_02"] = 2
        # recent_seen_ids 把 poem_01, poem_02, poem_04 放在最旧头部，确保不在末尾 K 滑窗内
        recent_ids = ["poem_01", "poem_02", "poem_04"] + [
            p["id"] for p in all_poems if p["id"] not in ("poem_01", "poem_02", "poem_04")
        ]

        probs = self.manager.compute_recommendation_probabilities(
            seen_counts=seen_counts,
            recent_seen_ids=recent_ids
        )
        self.assertAlmostEqual(sum(probs.values()), 1.0, places=6)
        # 滑窗末尾 K = (len(all_poems)-1)//2 首概率为 0.0
        k_win = (len(all_poems) - 1) // 2
        for pid in recent_ids[-k_win:]:
            self.assertEqual(probs[pid], 0.0)
        # poem_04 (seen=3) 的概率显著低于同等非点赞但 seen=1 的词
        unliked_seen1 = next(
            p["id"] for p in all_poems
            if p["id"] not in recent_ids[-k_win:] and p["id"] not in ("poem_01", "poem_02", "poem_04")
        )
        self.assertLess(probs["poem_04"], probs[unliked_seen1])
        # 已点赞 poem_01 (0.55^2) > 未点赞同标签倾向词或衰减比例正确
        self.assertGreater(probs["poem_01"], probs["poem_02"])

    def test_extreme_seen_count_decay_underflow_protection(self):
        """极端高浏览次数（如 700 次导致浮点数下溢）仍可安全归一化而不崩溃"""
        all_poems = self.manager.get_all_poems()
        seen_counts = {p["id"]: 700 for p in all_poems}
        recent_ids = [p["id"] for p in all_poems]
        probs = self.manager.compute_recommendation_probabilities(
            seen_counts=seen_counts,
            recent_seen_ids=recent_ids
        )
        self.assertEqual(len(probs), 365)
        self.assertAlmostEqual(sum(probs.values()), 1.0, places=5)

    def test_frontend_js_pick_next_poem_50_draws_and_client_sync(self):
        """调用 Node.js 真实执行 static/js/poetry.js，验证 50 连抽与双轨本地缓存合并同步"""
        node_bin = "/root/.nvm/versions/node/v24.12.0/bin/node"
        if not os.path.exists(node_bin):
            node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("Node.js 不可用")

        js_path = PROJECT_ROOT / "static" / "js" / "poetry.js"
        script = f"""
const assert = require("assert");
const fs = require("fs");

// Mock minimal localStorage + fetch
const store = {{}};
global.localStorage = {{
  getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
  setItem: (k, v) => {{ store[k] = String(v); }},
}};

const poems = JSON.parse(fs.readFileSync({json.dumps(str(REAL_POEMS_PATH))}, "utf8")).poems;
const engine = require({json.dumps(str(js_path))});
const {{ pickNextPoem, PoetryDataClient }} = engine;

// 1. 模拟 (poems.length + 10) 连抽（首屏展示 poem_01 + 二周目压测）
let seenCounts = {{}};
let recentSeenIds = [];
const likedPoemIds = new Set(["poem_01"]);
let current = poems[0];

function markLocal(id) {{
  seenCounts[id] = (seenCounts[id] || 0) + 1;
  recentSeenIds = recentSeenIds.filter(x => x !== id).concat([id]);
}}

markLocal(current.id);
const history = [current.id];

for (let i = 0; i < poems.length + 9; i++) {{
  const candidates = poems.filter(p => p.id !== current.id);
  const allSeen = candidates.every(p => (seenCounts[p.id] || 0) > 0);
  let forbidden = new Set();
  if (allSeen) {{
    const candidateSet = new Set(candidates.map(p => p.id));
    const recentInPool = recentSeenIds.filter(id => candidateSet.has(id));
    const k = Math.min(recentInPool.length, Math.floor((candidates.length - 1) / 2));
    forbidden = new Set(recentInPool.slice(-k));
  }}

  const next = pickNextPoem(poems, current.id, {{ "清丽婉约": 4.0 }}, {{
    seenCounts,
    recentSeenIds,
    likedPoemIds
  }});
  assert.ok(next && next.id, "must pick a poem");
  assert.notStrictEqual(next.id, current.id, "must not repeat current poem");
  if (!allSeen) {{
    assert.ok(!(seenCounts[next.id] > 0), "round 1 must never pick seen poem: " + next.id);
  }} else {{
    assert.ok(!forbidden.has(next.id), "round 2 must avoid recent window: " + next.id);
  }}
  markLocal(next.id);
  current = next;
  history.push(next.id);
}}

assert.strictEqual(new Set(history.slice(0, poems.length)).size, poems.length, "first round poems must be 100% unique");

// 2. 验证二周目频次指数降权统计显著性（相同得分两词：seen=1 vs seen=4）
const pairPool = [
  {{ id: "p_curr", tags: {{}} }},
  {{ id: "p_low", tags: {{}} }},
  {{ id: "p_high", tags: {{}} }},
];
let lowHits = 0;
let highHits = 0;
for (let t = 0; t < 2000; t++) {{
  const res = pickNextPoem(pairPool, "p_curr", {{}}, {{
    seenCounts: {{ p_curr: 1, p_low: 1, p_high: 4 }},
    recentSeenIds: ["p_low", "p_high", "p_curr"], // k = floor((2-1)/2) = 0
    likedPoemIds: []
  }});
  if (res.id === "p_low") lowHits++;
  else if (res.id === "p_high") highHits++;
}}
assert.ok(lowHits > highHits * 10, `expected p_low (${{lowHits}}) >> p_high (${{highHits}})`);

// 3. 验证 PoetryDataClient 本地缓存、按天去重、防旧缓存污染与管理员 Math.max 合并同步
let guestFetchCount = 0;
const guestClient = new PoetryDataClient(false);
guestClient._fetch = async () => {{
  guestFetchCount += 1;
  return {{ ok: true, json: async () => ({{}}) }};
}};
assert.deepStrictEqual(guestClient.getLocalPreferences().seen_counts, {{}});
assert.deepStrictEqual(guestClient.getLocalPreferences().recent_seen_ids, []);
assert.strictEqual(guestClient.recordEffectiveDwell("poem_10", 4), null, "<5s must not persist");
const g1 = guestClient.recordEffectiveDwell("poem_10", 5);
assert.strictEqual(g1.seen_counts.poem_10, 1);
assert.strictEqual(g1.counted_as_seen, true);
const g2 = guestClient.recordEffectiveDwell("poem_10", 8);
assert.strictEqual(g2.seen_counts.poem_10, 1, "guest same-day dwell must dedup");
assert.strictEqual(g2.already_counted_today, true);
assert.strictEqual(guestFetchCount, 0, "guest mode must never call /api/poetry/interaction");

// 清空 guest localStorage 后验证管理员态与防旧缓存污染
delete store["silver_blog_poetry_guest_v2"];
store["silver_blog_poetry_guest_v2"] = JSON.stringify({{
  seen_counts: {{ poem_88: 9 }},
  recent_seen_ids: ["poem_88"]
}});

const posted = [];
const adminClient = new PoetryDataClient(true);
adminClient._fetch = async (url, opts) => {{
  if (url.endsWith("/interaction")) {{
    posted.push(JSON.parse(opts.body));
    return {{ ok: true, json: async () => ({{ status: "success" }}) }};
  }}
  if (url.endsWith("/preferences")) {{
    return {{
      ok: true,
      json: async () => ({{
        status: "success",
        liked_poem_ids: [],
        liked_excerpts: [],
        tag_weights: {{}},
        seen_counts: {{ poem_01: 3, poem_02: 1 }},
        recent_seen_ids: ["poem_02", "poem_01"],
        seen_dates: {{ poem_01: "2026-11-24", poem_02: "2026-11-23" }}
      }})
    }};
  }}
  throw new Error("unexpected url: " + url);
}};

assert.strictEqual(adminClient.recordEffectiveDwell("poem_01", 4.9), null);
assert.strictEqual(posted.length, 0);

// 本地通过有效停留记录 poem_01 与 poem_09
adminClient.recordEffectiveDwell("poem_01", 5);
adminClient.recordEffectiveDwell("poem_09", 6);
assert.strictEqual(posted.length, 2);
assert.strictEqual(posted[0].action, "dwell");
assert.deepStrictEqual(posted[0].details, {{ dwell_seconds: 5, source: "poetry_hall" }});
assert.strictEqual(posted[1].action, "dwell");
assert.deepStrictEqual(posted[1].details, {{ dwell_seconds: 6, source: "poetry_hall" }});

(async () => {{
  const merged = await adminClient.getPreferences();
  assert.strictEqual(merged.seen_counts.poem_01, 3, "should take Math.max(server=3, local=1)");
  assert.strictEqual(merged.seen_counts.poem_02, 1);
  assert.strictEqual(merged.seen_counts.poem_09, 1, "should keep valid local dwell");
  assert.strictEqual(merged.seen_counts.poem_88, undefined, "legacy local entry without seen_dates must not pollute");
  assert.strictEqual(merged.recent_seen_ids[merged.recent_seen_ids.length - 1], "poem_09");
  console.log("JS_VERIFICATION_OK", JSON.stringify({{
    firstRoundUnique: new Set(history.slice(0, poems.length)).size,
    totalDraws: history.length,
    lowHits,
    highHits
  }}));
}})();
"""
        proc = subprocess.run(
            [node_bin, "-e", script],
            capture_output=True,
            text=True,
            timeout=15
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("JS_VERIFICATION_OK", proc.stdout)

    def test_frontend_js_sidebar_never_marks_seen_and_dwell_tracker_lifecycle(self):
        """调用 Node.js 验证 SidebarPoetryCard 绝不记已读，且 PoemDwellTracker 精确执行 5s 累计与后台暂停"""
        node_bin = "/root/.nvm/versions/node/v24.12.0/bin/node"
        if not os.path.exists(node_bin):
            node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("Node.js 不可用")

        js_path = PROJECT_ROOT / "static" / "js" / "poetry.js"
        script = f"""
const assert = require("assert");
const store = {{}};
global.localStorage = {{
  getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
  setItem: (k, v) => {{ store[k] = String(v); }},
}};
global.window = {{
  getSelection: () => null,
  addEventListener: () => {{}},
  removeEventListener: () => {{}},
}};

const engine = require({json.dumps(str(js_path))});
const {{ SidebarPoetryCard, PoemDwellTracker, PoetryDataClient, EFFECTIVE_DWELL_MS }} = engine;
assert.strictEqual(EFFECTIVE_DWELL_MS, 5000);

// 1. 验证 SidebarPoetryCard 初始化和翻卡绝不触发 recordEffectiveDwell 或写 seen_counts
function makeDomNode(id) {{
  return {{
    id,
    textContent: "",
    innerHTML: "",
    href: "",
    hidden: false,
    attrs: {{ "data-poem-id": "poem_01" }},
    children: [],
    classList: {{ toggle: () => {{}}, add: () => {{}}, remove: () => {{}} }},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return this.attrs[k] || null; }},
    addEventListener() {{}},
    appendChild(c) {{ this.children.push(c); }},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
  }};
}}
const sidebarNodes = {{
  sidebarCardInner: makeDomNode("sidebarCardInner"),
  sidebarQuoteLines: makeDomNode("sidebarQuoteLines"),
  sidebarAuthor: makeDomNode("sidebarAuthor"),
  sidebarBadge: makeDomNode("sidebarBadge"),
  sidebarLikeBtn: makeDomNode("sidebarLikeBtn"),
  sidebarBackLikeBtn: makeDomNode("sidebarBackLikeBtn"),
  sidebarBackTitle: makeDomNode("sidebarBackTitle"),
  sidebarBackAuthor: makeDomNode("sidebarBackAuthor"),
  sidebarPoemFull: makeDomNode("sidebarPoemFull"),
  sidebarEnterHallLink: makeDomNode("sidebarEnterHallLink"),
}};
const sidebarRoot = {{
  querySelector: (sel) => sidebarNodes[sel.replace(/^#/, "")] || null,
  querySelectorAll: () => [],
}};
global.document = {{
  visibilityState: "visible",
  createElement: () => makeDomNode("el"),
  getElementById: () => makeDomNode("toast"),
  addEventListener: () => {{}},
  removeEventListener: () => {{}},
}};

const sidebarInteractions = [];
let dwellCalls = 0;
const mockSidebarApi = {{
  async getDataset() {{
    return {{
      poems: [{{
        id: "poem_01",
        title: "临江仙",
        author: "晏几道",
        dynasty: "北宋",
        highlight: "落花人独立，微雨燕双飞。",
        content: ["落花人独立，微雨燕双飞。"],
        is_handwritten: true,
        tags: {{ style: "清丽婉约" }},
      }}],
    }};
  }},
  async getPreferences() {{
    return {{ liked_poem_ids: [], tag_weights: {{}}, seen_counts: {{}}, recent_seen_ids: [] }};
  }},
  recordEffectiveDwell() {{
    dwellCalls += 1;
  }},
  recordInteraction(poemId, action) {{
    sidebarInteractions.push({{ poemId, action }});
  }},
}};

(async () => {{
  const card = new SidebarPoetryCard(sidebarRoot, mockSidebarApi);
  await new Promise(r => setTimeout(r, 20));
  card.toggleFlip();
  assert.strictEqual(dwellCalls, 0, "SidebarPoetryCard must never call recordEffectiveDwell");
  assert.deepStrictEqual(card.seenCounts, {{}});
  assert.strictEqual(sidebarInteractions.length, 1);
  assert.strictEqual(sidebarInteractions[0].action, "flip");
  assert.strictEqual(store["silver_blog_poetry_guest_v2"], undefined, "Sidebar must not write seen_counts to localStorage");

  // 2. 验证 PoemDwellTracker 假时钟精确行为
  let nowMs = 10000;
  let visible = true;
  let nextTimerId = 1;
  const timers = new Map();
  const docListeners = {{}};
  const winListeners = {{}};
  const mockDoc = {{
    addEventListener: (ev, fn) => {{ (docListeners[ev] = docListeners[ev] || []).push(fn); }},
    removeEventListener: (ev, fn) => {{ docListeners[ev] = (docListeners[ev] || []).filter(x => x !== fn); }},
  }};
  const mockWin = {{
    addEventListener: (ev, fn) => {{ (winListeners[ev] = winListeners[ev] || []).push(fn); }},
    removeEventListener: (ev, fn) => {{ winListeners[ev] = (winListeners[ev] || []).filter(x => x !== fn); }},
  }};

  function advanceTime(ms) {{
    nowMs += ms;
    const due = [];
    for (const [id, item] of timers.entries()) {{
      if (item.fireAt <= nowMs) {{
        due.push([id, item.fn]);
      }}
    }}
    for (const [id, fn] of due) {{
      timers.delete(id);
      fn();
    }}
  }}

  const events = [];
  const tracker = new PoemDwellTracker({{
    thresholdMs: 5000,
    now: () => nowMs,
    isVisible: () => visible,
    setTimer: (fn, delay) => {{
      const id = nextTimerId++;
      timers.set(id, {{ fn, fireAt: nowMs + delay }});
      return id;
    }},
    clearTimer: (id) => {{ timers.delete(id); }},
    doc: mockDoc,
    win: mockWin,
    onEffectiveDwell: (poemId, dwellSeconds) => {{
      events.push({{ poemId, dwellSeconds }});
    }},
  }});

  // Case A: 停留 4.9 秒后 flush/切诗 -> 绝不触发
  tracker.trackPoem("poem_01");
  advanceTime(4900);
  assert.strictEqual(tracker.flush(), false);
  assert.strictEqual(events.length, 0, "4900ms must not report");

  // Case B: 停留 2s -> 切后台暂停 30s -> 回前台停留 2s (累计4s) -> 不触发 -> 再过 1s (累计5s) 精确触发一次
  tracker.trackPoem("poem_02");
  advanceTime(2000);
  visible = false;
  docListeners.visibilitychange.forEach(fn => fn());
  advanceTime(30000);
  assert.strictEqual(events.length, 0, "hidden time must not accumulate");

  visible = true;
  docListeners.visibilitychange.forEach(fn => fn());
  advanceTime(2000);
  assert.strictEqual(events.length, 0, "total 4000ms must not report yet");
  advanceTime(1000);
  assert.strictEqual(events.length, 1, "total 5000ms must trigger exactly once");
  assert.deepStrictEqual(events[0], {{ poemId: "poem_02", dwellSeconds: 5 }});

  // Case C: 同一首诗上报后继续停留与 flush 不会重复触发
  advanceTime(10000);
  tracker.flush();
  assert.strictEqual(events.length, 1);

  // Case D: 切换到第二首诗 poem_03 重置计时，满 5s 独立上报
  tracker.trackPoem("poem_03");
  advanceTime(5000);
  assert.strictEqual(events.length, 2);
  assert.deepStrictEqual(events[1], {{ poemId: "poem_03", dwellSeconds: 5 }});

  // Case E: 切回本会话已上报的 poem_02 不会重复上报
  tracker.trackPoem("poem_02");
  advanceTime(6000);
  assert.strictEqual(events.length, 2);

  // Case F: 浏览器 setTimeout 提前 1ms (4999ms) 唤醒时，应自动重调度剩余 1ms 并在满 5000ms 准确上报
  tracker.trackPoem("poem_04");
  nowMs += 4999;
  const earlyTimers = Array.from(timers.entries());
  assert.strictEqual(earlyTimers.length, 1);
  timers.delete(earlyTimers[0][0]);
  earlyTimers[0][1].fn();
  assert.strictEqual(events.length, 2, "4999ms early timer wake must not report yet");
  assert.strictEqual(timers.size, 1, "must reschedule remaining 1ms timer");
  advanceTime(1);
  assert.strictEqual(events.length, 3, "must report immediately after remaining 1ms");
  assert.deepStrictEqual(events[2], {{ poemId: "poem_04", dwellSeconds: 5 }});

  tracker.destroy();
  console.log("DWELL_TRACKER_JS_OK");
}})();
"""
        proc = subprocess.run(
            [node_bin, "-e", script],
            capture_output=True,
            text=True,
            timeout=15
        )
        self.assertEqual(proc.returncode, 0, f"Node dwell tracker test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("DWELL_TRACKER_JS_OK", proc.stdout)


    def test_frontend_js_salon_controller_xss_guard_and_draft_recovery(self):
        """调用 Node.js 验证 SalonController 转义渲染、开场品鉴、发送占位及失败恢复草稿"""
        node_bin = "/root/.nvm/versions/node/v24.12.0/bin/node"
        if not os.path.exists(node_bin):
            node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("Node.js 不可用")

        js_path = PROJECT_ROOT / "static" / "js" / "poetry.js"
        script = f"""
const assert = require("assert");
const {{ SalonController }} = require({json.dumps(str(js_path))});

function makeEl(id, tag = "div") {{
  const el = {{
    id,
    tagName: tag.toUpperCase(),
    className: "",
    textContent: "",
    _innerHTML: "",
    value: "",
    hidden: false,
    disabled: false,
    style: {{}},
    classList: {{
      _set: new Set(),
      add(...cls) {{ cls.forEach(c => this._set.add(c)); }},
      remove(...cls) {{ cls.forEach(c => this._set.delete(c)); }},
      toggle(c, force) {{
        if (force === true) {{ this._set.add(c); return true; }}
        if (force === false) {{ this._set.delete(c); return false; }}
        if (this._set.has(c)) {{ this._set.delete(c); return false; }}
        this._set.add(c); return true;
      }},
      contains(c) {{ return this._set.has(c); }}
    }},
    scrollHeight: 60,
    scrollTop: 0,
    attrs: {{}},
    children: [],
    listeners: {{}},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }},
    addEventListener(ev, fn) {{ (this.listeners[ev] = this.listeners[ev] || []).push(fn); }},
    appendChild(child) {{ this.children.push(child); return child; }},
    remove() {{}},
    focus() {{}},
    querySelectorAll(sel) {{
      if (sel.includes(".salon-msg")) {{
        return this.children.filter(c => c.className && (c.className.includes("salon-msg") || c.className.includes("salon-offline-note")));
      }}
      return [];
    }},
    querySelector(sel) {{
      if (sel.startsWith("#")) return elMap[sel.slice(1)] || null;
      return null;
    }}
  }};
  Object.defineProperty(el, "innerHTML", {{
    get() {{ return this._innerHTML; }},
    set(v) {{ this._innerHTML = String(v); }}
  }});
  el.querySelectorAll = (sel) => {{
    if (sel.includes(".salon-msg")) {{
      const kept = [];
      const removed = [];
      for (const c of el.children) {{
        if (c.className && (c.className.includes("salon-msg") || c.className.includes("salon-offline-note"))) {{
          c.remove = () => {{
            const idx = el.children.indexOf(c);
            if (idx >= 0) el.children.splice(idx, 1);
          }};
          removed.push(c);
        }} else kept.push(c);
      }}
      return removed;
    }}
    return [];
  }};
  return el;
}}

const elMap = {{
  salonCurrentPoemLabel: makeEl("salonCurrentPoemLabel", "span"),
  btnBackToTodayPoem: makeEl("btnBackToTodayPoem", "button"),
  salonMemoryCount: makeEl("salonMemoryCount", "b"),
  salonMessagesList: makeEl("salonMessagesList", "div"),
  salonEmptyState: makeEl("salonEmptyState", "div"),
  btnSalonAskOpening: makeEl("btnSalonAskOpening", "button"),
  salonComposerForm: makeEl("salonComposerForm", "form"),
  salonInput: makeEl("salonInput", "textarea"),
  btnSalonSend: makeEl("btnSalonSend", "button")
}};
const panel = makeEl("poetrySalonPanel", "section");
panel.setAttribute("data-today-poem-id", "poem_01");
panel.querySelector = (sel) => elMap[sel.replace(/^#/, "")] || null;

// Stub global document/window for createElement & toast
global.document = {{
  createElement: (tag) => makeEl("", tag),
  getElementById: () => makeEl("toastNotice", "div"),
  body: makeEl("body", "body")
}};

let shouldFailChat = false;
const mockApi = {{
  async getSalonThread(poemId) {{
    return {{
      status: "success",
      poem_id: poemId,
      messages: [{{ role: "assistant", content: "测试<script>alert(1)</script>\\n第二段", timestamp: "20:30" }}],
      memory_count: 5
    }};
  }},
  async postSalonChat(payload) {{
    if (shouldFailChat) {{
      throw new Error("诗斋茶炉暂未生火，请稍后再试");
    }}
    return {{
      status: "success",
      poem_id: payload.poem_id,
      messages: [
        {{ role: "user", content: payload.message || "opening", timestamp: "20:31" }},
        {{ role: "assistant", content: "Argon 回响。", timestamp: "20:31" }}
      ],
      memory_count: 6
    }};
  }}
}};

(async () => {{
  const ctrl = new SalonController(panel, mockApi);
  ctrl.onPoemChanged({{ id: "poem_02", dynasty: "北宋", author: "晏几道", title: "临江仙" }});
  await new Promise(r => setTimeout(r, 15));
  assert.strictEqual(elMap.btnBackToTodayPoem.hidden, false, "非今日诗应显示回到今日按钮");
  assert.strictEqual(elMap.salonMemoryCount.textContent, "5");
  const msgs = elMap.salonMessagesList.children.filter(c => c.className.includes("salon-msg"));
  assert.strictEqual(msgs.length, 1);
  assert.ok(!msgs[0].innerHTML.includes("<script>"), "必须转义 XSS 脚本标签");
  assert.ok(msgs[0].innerHTML.includes("&lt;script&gt;"));

  // 测试失败时恢复草稿不丢失
  shouldFailChat = true;
  elMap.salonInput.value = "别删掉这段草稿";
  await ctrl.sendChat();
  assert.strictEqual(elMap.salonInput.value, "别删掉这段草稿", "发送失败必须恢复输入框文字");

  // 测试成功发送更新消息数与记忆条数
  shouldFailChat = false;
  await ctrl.sendChat();
  assert.strictEqual(elMap.salonInput.value, "");
  assert.strictEqual(elMap.salonMemoryCount.textContent, "6");
  const msgsAfter = elMap.salonMessagesList.children.filter(c => c.className.includes("salon-msg"));
  assert.strictEqual(msgsAfter.length, 2);
  console.log("SALON_JS_OK");
}})();
"""
        proc = subprocess.run(
            [node_bin, "-e", script],
            capture_output=True,
            text=True,
            timeout=15
        )
        self.assertEqual(proc.returncode, 0, f"Node salon test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("SALON_JS_OK", proc.stdout)


    def test_frontend_js_salon_controller_async_polling_and_reload_recovery(self):
        """调用 Node.js 验证 SalonController async:true 轮询、慢提示、网络抖动容忍、失败回滚与刷页接力"""
        node_bin = "/root/.nvm/versions/node/v24.12.0/bin/node"
        if not os.path.exists(node_bin):
            node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("Node.js 不可用")

        js_path = PROJECT_ROOT / "static" / "js" / "poetry.js"
        script = f"""
const assert = require("assert");
const {{ SalonController }} = require({json.dumps(str(js_path))});

function makeEl(id, tag = "div") {{
  const el = {{
    id,
    tagName: tag.toUpperCase(),
    className: "",
    textContent: "",
    _innerHTML: "",
    value: "",
    hidden: false,
    disabled: false,
    style: {{}},
    classList: {{
      _set: new Set(),
      add(...cls) {{ cls.forEach(c => this._set.add(c)); }},
      remove(...cls) {{ cls.forEach(c => this._set.delete(c)); }},
      contains(c) {{ return this._set.has(c); }}
    }},
    scrollHeight: 60,
    scrollTop: 0,
    attrs: {{}},
    children: [],
    listeners: {{}},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }},
    addEventListener(ev, fn) {{ (this.listeners[ev] = this.listeners[ev] || []).push(fn); }},
    appendChild(child) {{ this.children.push(child); return child; }},
    remove() {{}},
    focus() {{ this._focused = true; }},
    querySelectorAll(sel) {{
      if (sel.includes(".salon-msg")) {{
        return this.children.filter(c => c.className && (c.className.includes("salon-msg") || c.className.includes("salon-offline-note")));
      }}
      return [];
    }},
    querySelector(sel) {{
      if (sel.startsWith("#")) return elMap[sel.slice(1)] || null;
      return null;
    }}
  }};
  Object.defineProperty(el, "innerHTML", {{
    get() {{ return this._innerHTML; }},
    set(v) {{ this._innerHTML = String(v); }}
  }});
  el.querySelectorAll = (sel) => {{
    if (sel.includes(".salon-msg")) {{
      const removed = [];
      for (const c of el.children) {{
        if (c.className && (c.className.includes("salon-msg") || c.className.includes("salon-offline-note"))) {{
          c.remove = () => {{
            const idx = el.children.indexOf(c);
            if (idx >= 0) el.children.splice(idx, 1);
          }};
          removed.push(c);
        }}
      }}
      return removed;
    }}
    return [];
  }};
  return el;
}}

const elMap = {{
  salonCurrentPoemLabel: makeEl("salonCurrentPoemLabel", "span"),
  btnBackToTodayPoem: makeEl("btnBackToTodayPoem", "button"),
  salonMemoryCount: makeEl("salonMemoryCount", "b"),
  salonMessagesList: makeEl("salonMessagesList", "div"),
  salonEmptyState: makeEl("salonEmptyState", "div"),
  btnSalonAskOpening: makeEl("btnSalonAskOpening", "button"),
  salonComposerForm: makeEl("salonComposerForm", "form"),
  salonInput: makeEl("salonInput", "textarea"),
  btnSalonSend: makeEl("btnSalonSend", "button")
}};
const panel = makeEl("poetrySalonPanel", "section");
panel.setAttribute("data-today-poem-id", "poem_01");
panel.querySelector = (sel) => elMap[sel.replace(/^#/, "")] || null;

const toastEl = makeEl("toastNotice", "div");
const toastMsgEl = makeEl("toastMessage", "span");
global.document = {{
  createElement: (tag) => makeEl("", tag),
  getElementById: (id) => (id === "toastMessage" ? toastMsgEl : toastEl),
  body: makeEl("body", "body")
}};

const wait = (ms) => new Promise(r => setTimeout(r, ms));

(async () => {{
  // 场景 1：sendChat -> async:true 受理 -> slowHint -> 偶发2次网络抖动不退回 -> 成功渲染
  let scenario = "chat_success";
  let chatPollStep = 0;
  let postedPayloads = [];
  const api = {{
    async getSalonThread(poemId, jobId) {{
      if (scenario === "init_idle") {{
        return {{ status: "success", poem_id: poemId, messages: [], memory_count: 1, pending: false, job_id: "", job_status: "idle", error_message: "" }};
      }}
      if (scenario === "chat_success") {{
        chatPollStep += 1;
        assert.strictEqual(jobId, "job_c1");
        if (chatPollStep === 1) {{
          return {{ status: "success", poem_id: poemId, messages: [{{ role: "user", content: "这句好妙" }}], memory_count: 1, pending: true, job_id: "job_c1", job_status: "running", error_message: "" }};
        }}
        if (chatPollStep <= 3) {{
          return {{ status: "success", poem_id: poemId, messages: [], memory_count: 0, upstream_offline: true }};
        }}
        return {{
          status: "success",
          poem_id: poemId,
          messages: [
            {{ role: "user", content: "这句好妙" }},
            {{ role: "assistant", content: "是呀，清气扑面而来喵。" }}
          ],
          memory_count: 2,
          pending: false,
          job_id: "job_c1",
          job_status: "done",
          error_message: ""
        }};
      }}
      if (scenario === "chat_error") {{
        return {{
          status: "success",
          poem_id: poemId,
          messages: [{{ role: "user", content: "旧消息" }}],
          memory_count: 2,
          pending: false,
          job_id: "job_err",
          job_status: "error",
          error_message: "后台超时啦"
        }};
      }}
      if (scenario === "opening_async") {{
        chatPollStep += 1;
        if (chatPollStep === 1) {{
          return {{ status: "success", poem_id: poemId, messages: [], memory_count: 2, pending: true, job_id: "job_open", job_status: "running", error_message: "" }};
        }}
        return {{
          status: "success",
          poem_id: poemId,
          messages: [{{ role: "assistant", content: "茶泡好了，先看这首开篇。" }}],
          memory_count: 3,
          pending: false,
          job_id: "job_open",
          job_status: "done",
          error_message: ""
        }};
      }}
      if (scenario === "reload_pending") {{
        chatPollStep += 1;
        if (chatPollStep === 1) {{
          return {{ status: "success", poem_id: poemId, messages: [{{ role: "user", content: "刷新前发的词" }}], memory_count: 3, pending: true, job_id: "job_reload", job_status: "running", error_message: "" }};
        }}
        return {{
          status: "success",
          poem_id: poemId,
          messages: [
            {{ role: "user", content: "刷新前发的词" }},
            {{ role: "assistant", content: "刷新后自动接上啦。" }}
          ],
          memory_count: 4,
          pending: false,
          job_id: "job_reload",
          job_status: "done",
          error_message: ""
        }};
      }}
      return {{ status: "success", poem_id: poemId, messages: [], memory_count: 0 }};
    }},
    async postSalonChat(payload) {{
      postedPayloads.push(payload);
      if (scenario === "chat_success") {{
        return {{ status: "accepted", pending: true, job_id: "job_c1", poem_id: payload.poem_id, messages: [{{ role: "user", content: payload.message }}], memory_count: 1 }};
      }}
      if (scenario === "chat_error") {{
        return {{ status: "accepted", pending: true, job_id: "job_err", poem_id: payload.poem_id, messages: [{{ role: "user", content: payload.message }}], memory_count: 2 }};
      }}
      if (scenario === "opening_async") {{
        return {{ status: "accepted", pending: true, job_id: "job_open", poem_id: payload.poem_id, messages: [], memory_count: 2 }};
      }}
      throw new Error("unexpected");
    }}
  }};

  const ctrl = new SalonController(panel, api, {{ pollIntervalMs: 15, slowHintDelayMs: 5, maxPollMs: 5000 }});
  scenario = "init_idle";
  ctrl.onPoemChanged({{ id: "poem_01", dynasty: "北宋", author: "晏几道", title: "临江仙" }});
  await wait(25);

  scenario = "chat_success";
  chatPollStep = 0;
  elMap.salonInput.value = "这句好妙";
  await ctrl.sendChat();
  assert.strictEqual(postedPayloads[0].async, true, "sendChat must send async: true");
  assert.strictEqual(ctrl.isBusy, true, "must remain busy while polling after accepted");
  assert.strictEqual(elMap.btnSalonSend.disabled, true);

  // 等待一次轮询触发 slowHint
  await wait(22);
  let renderedMsgs = elMap.salonMessagesList.children.filter(c => c.className.includes("salon-msg"));
  assert.ok(renderedMsgs.some(m => m.className.includes("is-pending") && m.innerHTML.includes("翻检诗卷细品字句")), "should update slow hint while waiting");

  // 等待轮询完成（历经2次网络抖动容忍后成功）
  await wait(80);
  assert.strictEqual(ctrl.isBusy, false, "should release busy after done");
  assert.strictEqual(elMap.btnSalonSend.disabled, false);
  assert.strictEqual(elMap.salonInput.value, "");
  assert.strictEqual(elMap.salonMemoryCount.textContent, "2");
  renderedMsgs = elMap.salonMessagesList.children.filter(c => c.className.includes("salon-msg"));
  assert.strictEqual(renderedMsgs.length, 2);
  assert.ok(renderedMsgs[1].innerHTML.includes("清气扑面而来喵"));

  // 场景 2：轮询返回 job_status === error -> 恢复 prevMessages 与草稿
  scenario = "chat_error";
  ctrl.messages = [{{ role: "user", content: "旧消息" }}];
  elMap.salonInput.value = "差点丢掉的句子";
  await ctrl.sendChat();
  assert.strictEqual(ctrl.isBusy, true);
  await wait(35);
  assert.strictEqual(ctrl.isBusy, false);
  assert.strictEqual(elMap.salonInput.value, "差点丢掉的句子", "must restore draft on async job error");
  assert.strictEqual(ctrl.messages.length, 1);

  // 场景 3：askOpening async: true -> 烹茶展卷占位 -> 轮询结束
  scenario = "opening_async";
  chatPollStep = 0;
  ctrl.messages = [];
  await ctrl.askOpening();
  assert.strictEqual(postedPayloads[2].async, true);
  assert.strictEqual(ctrl.isBusy, true);
  renderedMsgs = elMap.salonMessagesList.children.filter(c => c.className.includes("salon-msg"));
  assert.ok(renderedMsgs.some(m => m.innerHTML.includes("烹茶展卷")));
  await wait(55);
  assert.strictEqual(ctrl.isBusy, false);
  assert.strictEqual(ctrl.messages.length, 1);
  assert.strictEqual(elMap.salonMemoryCount.textContent, "3");

  // 场景 4：刷新页面后 loadThread 发现 pending=true -> 自动接力轮询刷新出来
  scenario = "reload_pending";
  chatPollStep = 0;
  ctrl.onPoemChanged({{ id: "poem_03", dynasty: "唐代", author: "李白", title: "玉阶怨" }});
  await wait(10);
  assert.strictEqual(ctrl.isBusy, true, "loadThread with pending=true should enter busy state");
  renderedMsgs = elMap.salonMessagesList.children.filter(c => c.className.includes("salon-msg"));
  assert.ok(renderedMsgs.some(m => m.className.includes("is-pending")), "should show pending placeholder after reload");
  await wait(45);
  assert.strictEqual(ctrl.isBusy, false);
  assert.strictEqual(ctrl.messages.length, 2);
  assert.ok(ctrl.messages[1].content.includes("刷新后自动接上啦"));
  assert.strictEqual(elMap.salonMemoryCount.textContent, "4");

  // 场景 5：连续 4 次网络失败超过容忍阈值 -> 停止轮询并恢复草稿
  scenario = "chat_network_fail";
  const failApi = {{
    async getSalonThread() {{
      return {{ status: "success", poem_id: "poem_01", messages: [], memory_count: 0, upstream_offline: true }};
    }},
    async postSalonChat(payload) {{
      return {{ status: "accepted", pending: true, job_id: "job_net_fail", poem_id: payload.poem_id, messages: [{{ role: "user", content: payload.message }}], memory_count: 4 }};
    }}
  }};
  const ctrlFail = new SalonController(panel, failApi, {{ pollIntervalMs: 10, slowHintDelayMs: 5, maxPollMs: 5000 }});
  ctrlFail.currentPoem = {{ id: "poem_01", dynasty: "北宋", author: "晏几道", title: "临江仙" }};
  ctrlFail.messages = [{{ role: "user", content: "原有对话" }}];
  elMap.salonInput.value = "断网保留草稿";
  await ctrlFail.sendChat();
  assert.strictEqual(ctrlFail.isBusy, true);
  await wait(80);
  assert.strictEqual(ctrlFail.isBusy, false, "should stop polling after >3 consecutive errors");
  assert.strictEqual(elMap.salonInput.value, "断网保留草稿", "should restore draft after >3 consecutive network errors");
  assert.strictEqual(ctrlFail.messages.length, 1);

  console.log("SALON_ASYNC_POLL_JS_OK");
}})();
"""
        proc = subprocess.run(
            [node_bin, "-e", script],
            capture_output=True,
            text=True,
            timeout=15
        )
        self.assertEqual(proc.returncode, 0, f"Node async poll test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("SALON_ASYNC_POLL_JS_OK", proc.stdout)


class TestPoetrySalonDaemonAsync(unittest.TestCase):
    """验证 /opt/argon-hub/poetry_salon_daemon.py 异步受理、防重并发、即时落盘、回滚与同步兼容"""

    def setUp(self):
        daemon_path = Path("/opt/argon-hub/poetry_salon_daemon.py")
        if not daemon_path.exists():
            self.skipTest("poetry_salon_daemon.py not present")
        import importlib.util
        import urllib.request
        from http.server import ThreadingHTTPServer

        spec = importlib.util.spec_from_file_location("poetry_salon_daemon_test_mod", str(daemon_path))
        self.daemon = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.daemon)

        self.tmp_dir = tempfile.TemporaryDirectory()
        self.base_tmp = Path(self.tmp_dir.name)
        self.patches = [
            patch.object(self.daemon, "BLOG_DATA_DIR", self.base_tmp),
            patch.object(self.daemon, "CHATS_FILE", self.base_tmp / "poetry_chats.json"),
            patch.object(self.daemon, "MEMORY_FILE", self.base_tmp / "poetry_memory.json"),
            patch.object(self.daemon, "SALON_LOCK_FILE", self.base_tmp / "poetry_salon.lock"),
            patch.object(self.daemon, "USER_DATA_FILE", self.base_tmp / "poetry_user_data.json"),
        ]
        for p in self.patches:
            p.start()
        self.daemon._ACTIVE_JOBS.clear()
        self.daemon.ensure_data_files()

        ThreadingHTTPServer.allow_reuse_address = True
        ThreadingHTTPServer.daemon_threads = True
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.daemon.PoetrySalonHandler)
        self.port = self.server.server_address[1]
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.urllib_request = urllib.request

    def tearDown(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        finally:
            for p in reversed(self.patches):
                p.stop()
            self.tmp_dir.cleanup()

    def _get(self, path):
        req = self.urllib_request.Request(f"http://127.0.0.1:{self.port}{path}", method="GET")
        with self.urllib_request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def _post(self, path, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = self.urllib_request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=raw,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.urllib_request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_async_chat_persists_user_immediately_dedups_and_completes(self):
        gate = threading.Event()
        seen_existing_lens = []

        def fake_invoke(**kwargs):
            seen_existing_lens.append(len(kwargs["existing_messages"]))
            gate.wait(timeout=3)
            return "夜深诗冷，这句正妙。<poetry_memo>偏爱雪梅清逸句</poetry_memo>", "cid_test_1"

        poem = {"id": "poem_01", "title": "临江仙", "author": "晏几道", "dynasty": "北宋", "content": ["梦后楼台高锁"]}
        with patch.object(self.daemon, "_invoke_salon_agent", side_effect=fake_invoke):
            status, acc = self._post("/salon/chat", {"poem": poem, "message": "请问这句妙在哪里", "async": True})
            self.assertEqual(status, 200)
            self.assertEqual(acc["status"], "accepted")
            self.assertTrue(acc["pending"])
            self.assertTrue(acc["job_id"])
            self.assertEqual(len(acc["messages"]), 1)
            self.assertEqual(acc["messages"][0]["role"], "user")

            # 并发防重：任务运行期间再发请求应直接返回同一 job_id 且不重复插入消息
            _, dup = self._post("/salon/chat", {"poem": poem, "message": "重复点发送", "async": True})
            self.assertEqual(dup["job_id"], acc["job_id"])
            self.assertEqual(len(dup["messages"]), 1)

            # 轮询期间应返回 pending=True 与运行态 job_status
            _, mid = self._get(f"/salon/thread?poem_id=poem_01&job_id={acc['job_id']}")
            self.assertTrue(mid["pending"])
            self.assertEqual(mid["job_status"], "running")
            self.assertEqual(len(mid["messages"]), 1)

            # 放行后台任务并等待完成
            gate.set()
            deadline = time.time() + 3
            done = None
            while time.time() < deadline:
                _, done = self._get(f"/salon/thread?poem_id=poem_01&job_id={acc['job_id']}")
                if not done["pending"]:
                    break
                time.sleep(0.02)

        self.assertIsNotNone(done)
        self.assertFalse(done["pending"])
        self.assertEqual(done["job_status"], "done")
        self.assertEqual(done["error_message"], "")
        self.assertEqual(len(done["messages"]), 2, "user 消息不能重复插入，最终应恰好 1 条 user + 1 条 assistant")
        self.assertEqual(done["messages"][0]["role"], "user")
        self.assertEqual(done["messages"][1]["role"], "assistant")
        self.assertEqual(done["memory_count"], 1)
        self.assertEqual(seen_existing_lens, [0], "传给 _invoke_salon_agent 的 existing_messages 不应包含刚插入的 user 消息")

    def test_async_chat_error_rolls_back_user_message_and_sync_mode_preserved(self):
        poem = {"id": "poem_02", "title": "鹧鸪天", "author": "晏几道", "dynasty": "北宋", "content": ["彩袖殷勤捧玉钟"]}

        with patch.object(self.daemon, "_invoke_salon_agent", side_effect=RuntimeError("mock failure")):
            _, acc = self._post("/salon/chat", {"poem": poem, "message": "会被回滚的消息", "async": True})
            deadline = time.time() + 3
            final = None
            while time.time() < deadline:
                _, final = self._get(f"/salon/thread?poem_id=poem_02&job_id={acc['job_id']}")
                if not final["pending"]:
                    break
                time.sleep(0.02)

        self.assertFalse(final["pending"])
        self.assertEqual(final["job_status"], "error")
        self.assertIn("mock failure", final["error_message"])
        self.assertEqual(final["messages"], [], "后台失败必须回滚删掉未获回复的 user 消息")

        # 同步模式（不传 async）必须 100% 保持原有阻塞并返回 status=success
        with patch.object(self.daemon, "_invoke_salon_agent", return_value=("同步回复正文", "cid_sync")):
            _, sync_res = self._post("/salon/chat", {"poem": poem, "message": "同步提问"})
        self.assertEqual(sync_res["status"], "success")
        self.assertEqual(sync_res["reply"], "同步回复正文")
        self.assertEqual(len(sync_res["messages"]), 2)

        # evening_opening async=True：已有消息直接同步返回 skipped=True；空线程时走异步生成并落盘
        _, skip_res = self._post("/salon/evening_opening", {"poem": poem, "async": True})
        self.assertEqual(skip_res["status"], "success")
        self.assertTrue(skip_res.get("skipped"))

        poem_empty = {"id": "poem_03", "title": "水调歌头", "author": "苏轼", "dynasty": "北宋", "content": ["明月几时有"]}
        with patch.object(self.daemon, "_invoke_salon_agent", return_value=("今夜月明，先斟一盏清茶。", "cid_open")):
            _, open_acc = self._post("/salon/evening_opening", {"poem": poem_empty, "async": True})
            self.assertEqual(open_acc["status"], "accepted")
            self.assertTrue(open_acc["pending"])
            deadline = time.time() + 3
            open_done = None
            while time.time() < deadline:
                _, open_done = self._get(f"/salon/thread?poem_id=poem_03&job_id={open_acc['job_id']}")
                if not open_done["pending"]:
                    break
                time.sleep(0.02)
        self.assertIsNotNone(open_done)
        self.assertFalse(open_done["pending"])
        self.assertEqual(open_done["job_status"], "done")
        self.assertEqual(len(open_done["messages"]), 1)
        self.assertEqual(open_done["messages"][0]["source"], "opening")

        # 超时过期判定（>300s 视为过期 error，不再 pending）
        with self.daemon._ACTIVE_JOBS_LOCK:
            self.daemon._ACTIVE_JOBS["poem_stale"] = {
                "job_id": "job_old",
                "mode": "chat",
                "status": "running",
                "error": "",
                "started_at": time.time() - 350,
                "updated_at": time.time() - 350,
            }
        _, stale = self._get("/salon/thread?poem_id=poem_stale")
        self.assertFalse(stale["pending"])
        self.assertEqual(stale["job_status"], "error")


class TestPoetryArtisanRedesign(unittest.TestCase):
    """维度 10：诗斋器物美学重设计、默认直展全篇与双面器物联动校验"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.user_data_path = Path(self.temp_dir.name) / "poetry_user_data.json"
        self.lock_path = Path(self.temp_dir.name) / ".poetry_user_data.lock"
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.app.config["POETRY_ALLOW_ANONYMOUS_WRITE"] = True
        self.app.config["POETRY_USER_DATA_PATH"] = str(self.user_data_path)
        self.test_manager = PoetryManager(
            poems_path=str(REAL_POEMS_PATH),
            user_data_path=str(self.user_data_path),
            lock_path=str(self.lock_path),
        )
        self.manager_patcher = patch("app.routes.get_poetry_manager", return_value=self.test_manager)
        self.manager_patcher.start()
        self.client = self.app.test_client()

    def tearDown(self):
        self.manager_patcher.stop()
        self.temp_dir.cleanup()

    def test_poetry_hall_defaults_to_full_poem_expanded_while_homepage_stays_front(self):
        """/poetry 默认直展背面全篇（#immersiveCardInner 含 is-flipped），首页卡片仍默认词眼正面"""
        fake_blogs = [
            {
                "title": "测试文章",
                "year": "2026",
                "month": "11",
                "html_title": "test-blog",
                "content": "测试正文",
                "date": "2026-11-12",
                "category": "随笔",
            }
        ]
        with patch("app.routes.dbHelper.get_recent_blogs", return_value=fake_blogs), \
             patch("app.routes.dbHelper.get_all_categories", return_value=[{"name": "随笔", "num": 1}]), \
             patch("app.routes.dbHelper.get_all_date", return_value=[{"year": "2026", "month": "11", "num": 1}]):
            home_html = self.client.get("/").get_data(as_text=True)

        self.assertIn('class="poetry-flip-grid" id="sidebarCardInner"', home_html)

        with self.client.session_transaction() as sess:
            sess[ADMIN_SESSION_KEY] = True
        hall_html = self.client.get("/poetry").get_data(as_text=True)

        self.assertIn('class="poetry-flip-grid poetry-stage-card is-flipped" id="immersiveCardInner"', hall_html)
        self.assertNotIn("poetry-stage-controls", hall_html)
        self.assertIn("poetry.css?v=20261206-stream", hall_html)
        self.assertIn("poetry.js?v=20261206-stream", hall_html)
        self.assertIn('class="page-curl-trigger" id="btnFlipCard"', hall_html)
        self.assertNotIn('id="btnFlipCard" type="button" data-hall-flip-trigger', hall_html)
        self.assertIn('id="flipCardLabel">合回词眼</span>', hall_html)
        self.assertIn("data-hall-flip-trigger", hall_html)
        self.assertIn("seal-stamp-btn", hall_html)
        self.assertIn("data-hall-like-trigger", hall_html)
        self.assertIn('id="btnImmLike"', hall_html)
        self.assertIn('class="poetry-notebook-panel"', hall_html)
        self.assertIn("data-stitched-notebook", hall_html)
        self.assertIn("book-stitches", hall_html)
        self.assertIn("notebook-ear-tabs", hall_html)

    def test_poetry_css_removes_verse_scrollbox_and_rectangular_highlight(self):
        """poetry.css 中 .stage-back-verses 无 max-height/overflow-y 截断且圈点无矩形底框"""
        css_text = (PROJECT_ROOT / "static" / "css" / "poetry.css").read_text(encoding="utf-8")
        self.assertNotIn("max-height: 380px;", css_text)
        self.assertIn(".page-curl-trigger", css_text)
        self.assertIn(".seal-stamp-btn", css_text)
        self.assertIn(".poetry-notebook-panel::before", css_text)
        self.assertIn(".verse-line-text::after", css_text)

    def test_frontend_js_poetry_hall_defaults_flipped_preserves_curl_and_syncs_seals(self):
        """调用 Node.js 验证 PoetryHallApp 默认全篇展开、backToTodayPoem 保持展开、翻面不破坏翘角与双面方印同步"""
        node_bin = "/root/.nvm/versions/node/v24.12.0/bin/node"
        if not os.path.exists(node_bin):
            node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("Node.js 不可用")

        js_path = PROJECT_ROOT / "static" / "js" / "poetry.js"
        script = f"""
const assert = require("assert");
const store = {{}};
global.localStorage = {{
  getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
  setItem: (k, v) => {{ store[k] = String(v); }},
}};
global.window = {{
  innerWidth: 1280,
  location: {{ pathname: "/poetry", search: "" }},
  history: {{ replaceState: () => {{}} }},
  getSelection: () => ({{ isCollapsed: true, rangeCount: 0, toString: () => "" }}),
  addEventListener: () => {{}},
  removeEventListener: () => {{}},
}};

function makeEl(id, tag = "div", initialClasses = []) {{
  const el = {{
    id,
    tagName: tag.toUpperCase(),
    textContent: "",
    _innerHTML: "",
    hidden: false,
    offsetWidth: 40,
    style: {{}},
    attrs: {{}},
    children: [],
    listeners: {{}},
    classList: {{
      _set: new Set(initialClasses),
      add(...cls) {{ cls.forEach(c => this._set.add(c)); }},
      remove(...cls) {{ cls.forEach(c => this._set.delete(c)); }},
      toggle(c, force) {{
        if (force === true) {{ this._set.add(c); return true; }}
        if (force === false) {{ this._set.delete(c); return false; }}
        if (this._set.has(c)) {{ this._set.delete(c); return false; }}
        this._set.add(c); return true;
      }},
      contains(c) {{ return this._set.has(c); }}
    }},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }},
    addEventListener(ev, fn) {{ (this.listeners[ev] = this.listeners[ev] || []).push(fn); }},
    appendChild(child) {{ this.children.push(child); return child; }},
    contains() {{ return false; }},
    closest() {{ return null; }},
    scrollIntoView() {{}},
    querySelector(sel) {{
      if (sel === ".page-curl-label") return this._curlLabel || null;
      if (sel === ".seal-caption") return this._sealCaption || null;
      return null;
    }},
    querySelectorAll() {{ return []; }}
  }};
  Object.defineProperty(el, "innerHTML", {{
    get() {{ return this._innerHTML; }},
    set(v) {{ this._innerHTML = String(v); }}
  }});
  return el;
}}

const flipLabel = makeEl("flipCardLabel", "span");
flipLabel.textContent = "合回词眼";
const btnFlipCard = makeEl("btnFlipCard", "button", ["page-curl-trigger"]);
btnFlipCard._curlLabel = flipLabel;

const backSealCaption = makeEl("immLikeBtnText", "span");
backSealCaption.textContent = "落印心赏";
const btnImmLike = makeEl("btnImmLike", "button", ["seal-stamp-btn"]);
btnImmLike.setAttribute("data-poem-id", "poem_01");
btnImmLike._sealCaption = backSealCaption;

const frontSealCaption = makeEl("", "span");
frontSealCaption.textContent = "落印心赏";
const frontLikeTrigger = makeEl("", "button", ["seal-stamp-btn"]);
frontLikeTrigger.setAttribute("data-poem-id", "poem_01");
frontLikeTrigger._sealCaption = frontSealCaption;

const innerGrid = makeEl("immersiveCardInner", "div", ["poetry-flip-grid", "poetry-stage-card", "is-flipped"]);
const backVerses = makeEl("stageBackVerses", "div");
const backKicker = makeEl("stageBackKicker", "span");
const backTitle = makeEl("stageBackTitle", "h3");
const backAuthor = makeEl("stageBackAuthor", "span");
const genreLabel = makeEl("stageGenreLabel", "span");
const quoteLines = makeEl("stageQuoteLines", "blockquote");
const frontAuthor = makeEl("stageFrontAuthor", "p");
const frontTags = makeEl("stageFrontTags", "div");
const toastEl = makeEl("toastNotice", "div");
const toastMsg = makeEl("toastMessage", "span");
toastEl.querySelector = () => toastMsg;

const nodeById = {{
  immersiveCardInner: innerGrid,
  btnFlipCard,
  btnImmLike,
  immLikeBtnText: backSealCaption,
  stageBackKicker: backKicker,
  stageBackTitle: backTitle,
  stageBackAuthor: backAuthor,
  stageBackVerses: backVerses,
  stageGenreLabel: genreLabel,
  stageQuoteLines: quoteLines,
  stageFrontAuthor: frontAuthor,
  stageFrontTags: frontTags,
}};

const rootEl = makeEl("poetryHall", "main");
rootEl.querySelector = (sel) => nodeById[sel.replace(/^#/, "")] || null;
rootEl.querySelectorAll = (sel) => {{
  if (sel === "[data-hall-like-trigger]") return [frontLikeTrigger];
  return [];
}};

global.document = {{
  visibilityState: "visible",
  createElement: (tag) => makeEl("", tag),
  getElementById: (id) => (id === "toastNotice" ? toastEl : (id === "toastMessage" ? toastMsg : null)),
  addEventListener: () => {{}},
  removeEventListener: () => {{}},
}};

const {{ PoetryHallApp }} = require({json.dumps(str(js_path))});
const poems = [
  {{
    id: "poem_01",
    title: "临江仙·浅酒欲邀谁劝",
    author: "晏几道",
    dynasty: "北宋",
    cipai: "临江仙",
    highlight: "浅酒欲邀谁劝，深情惟有君知。",
    content: ["浅酒欲邀谁劝，深情惟有君知。"],
    tags: {{ style: "清丽婉约" }},
    is_handwritten: true,
  }},
  {{
    id: "poem_02",
    title: "江城子",
    author: "卢祖皋",
    dynasty: "南宋",
    cipai: "江城子",
    highlight: "载酒买花年少事",
    content: ["画楼帘幕卷新晴。"],
    tags: {{ style: "清疏" }},
    is_handwritten: false,
  }},
];
let likedIds = [];
const mockApi = {{
  isAuthenticated: true,
  async getDataset() {{ return {{ poems, total: 2 }}; }},
  async getPreferences() {{ return {{ liked_poem_ids: likedIds.slice(), liked_excerpts: [], tag_weights: {{}}, seen_counts: {{}}, recent_seen_ids: [] }}; }},
  recordEffectiveDwell() {{ return null; }},
  recordInteraction() {{}},
  async togglePoemLike(poem, willLike) {{
    likedIds = willLike ? [poem.id] : [];
    return {{ liked_poem_ids: likedIds.slice(), tag_weights: {{}} }};
  }},
}};

(async () => {{
  const app = new PoetryHallApp(rootEl, mockApi);
  await new Promise(r => setTimeout(r, 20));

  assert.strictEqual(app.isFlipped, true, "PoetryHallApp must default to flipped full poem");
  assert.strictEqual(innerGrid.classList.contains("is-flipped"), true);
  assert.strictEqual(backKicker.textContent, "北宋 · 临江仙");
  assert.strictEqual(backAuthor.textContent, "晏几道");

  // 翻回正面词眼，不应覆写 btnFlipCard 本身而应只更新 flipLabel
  app.toggleFlip();
  assert.strictEqual(app.isFlipped, false);
  assert.strictEqual(flipLabel.textContent, "展卷全篇");
  assert.strictEqual(btnFlipCard.textContent, "", "must not overwrite btnFlipCard inner DOM");

  // backToTodayPoem 应确保回到今日诗笺时仍保持全篇展开态
  app.currentPoem = poems[1];
  app.backToTodayPoem();
  assert.strictEqual(app.currentPoem.id, "poem_01");
  assert.strictEqual(app.isFlipped, true, "backToTodayPoem must restore full poem expanded state");
  assert.strictEqual(flipLabel.textContent, "合回词眼");

  // 双面朱砂方印同步落印与取消
  await app.toggleCurrentPoemLike();
  assert.strictEqual(btnImmLike.classList.contains("is-liked"), true);
  assert.strictEqual(btnImmLike.classList.contains("is-stamped"), true);
  assert.strictEqual(frontLikeTrigger.classList.contains("is-liked"), true);
  assert.strictEqual(frontLikeTrigger.classList.contains("is-stamped"), true);
  assert.strictEqual(backSealCaption.textContent, "已落心赏印");
  assert.strictEqual(frontSealCaption.textContent, "已落心赏印");

  await app.toggleCurrentPoemLike();
  assert.strictEqual(btnImmLike.classList.contains("is-liked"), false);
  assert.strictEqual(frontLikeTrigger.classList.contains("is-liked"), false);
  assert.strictEqual(backSealCaption.textContent, "落印心赏");
  assert.strictEqual(frontSealCaption.textContent, "落印心赏");

  app.dwellTracker.destroy();
  console.log("ARTISAN_REDESIGN_JS_OK");
}})();
"""
        proc = subprocess.run(
            [node_bin, "-e", script],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"Node artisan test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("ARTISAN_REDESIGN_JS_OK", proc.stdout)

    def test_frontend_js_salon_controller_sse_streaming_and_fallback(self):
        """调用 Node.js 验证 SalonController 真 SSE 流式输出、中文思考摘要、原地更新、切诗关闭与断线降级轮询"""
        node_bin = "/root/.nvm/versions/node/v24.12.0/bin/node"
        if not os.path.exists(node_bin):
            node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("Node.js 不可用")

        js_path = PROJECT_ROOT / "static" / "js" / "poetry.js"
        script = f"""
const assert = require("assert");
const {{ SalonController }} = require({json.dumps(str(js_path))});

function makeEl(id, tag = "div") {{
  const el = {{
    id,
    tagName: tag.toUpperCase(),
    className: "",
    textContent: "",
    _innerHTML: "",
    value: "",
    hidden: false,
    disabled: false,
    style: {{}},
    classList: {{
      _set: new Set(),
      add(...cls) {{ cls.forEach(c => this._set.add(c)); }},
      remove(...cls) {{ cls.forEach(c => this._set.delete(c)); }},
      contains(c) {{ return this._set.has(c); }}
    }},
    scrollHeight: 120,
    clientHeight: 100,
    scrollTop: 20,
    attrs: {{}},
    children: [],
    listeners: {{}},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }},
    addEventListener(ev, fn) {{ (this.listeners[ev] = this.listeners[ev] || []).push(fn); }},
    appendChild(child) {{ this.children.push(child); return child; }},
    remove() {{}},
    focus() {{ this._focused = true; }},
    querySelector(sel) {{
      if (sel.startsWith("#")) return elMap[sel.slice(1)] || null;
      return null;
    }}
  }};
  Object.defineProperty(el, "innerHTML", {{
    get() {{ return this._innerHTML; }},
    set(v) {{ this._innerHTML = String(v); }}
  }});
  el.querySelectorAll = (sel) => {{
    if (sel.includes(".salon-msg")) {{
      const removed = [];
      for (const c of el.children) {{
        if (c.className && (c.className.includes("salon-msg") || c.className.includes("salon-offline-note"))) {{
          c.remove = () => {{
            const idx = el.children.indexOf(c);
            if (idx >= 0) el.children.splice(idx, 1);
          }};
          removed.push(c);
        }}
      }}
      return removed;
    }}
    return [];
  }};
  return el;
}}

const elMap = {{
  salonCurrentPoemLabel: makeEl("salonCurrentPoemLabel", "span"),
  btnBackToTodayPoem: makeEl("btnBackToTodayPoem", "button"),
  salonMemoryCount: makeEl("salonMemoryCount", "b"),
  salonMessagesList: makeEl("salonMessagesList", "div"),
  salonEmptyState: makeEl("salonEmptyState", "div"),
  btnSalonAskOpening: makeEl("btnSalonAskOpening", "button"),
  salonComposerForm: makeEl("salonComposerForm", "form"),
  salonInput: makeEl("salonInput", "textarea"),
  btnSalonSend: makeEl("btnSalonSend", "button")
}};
const panel = makeEl("poetrySalonPanel", "section");
panel.setAttribute("data-today-poem-id", "poem_01");
panel.querySelector = (sel) => elMap[sel.replace(/^#/, "")] || null;

const toastEl = makeEl("toastNotice", "div");
const toastMsgEl = makeEl("toastMessage", "span");
global.document = {{
  createElement: (tag) => makeEl("", tag),
  getElementById: (id) => (id === "toastMessage" ? toastMsgEl : toastEl),
  body: makeEl("body", "body")
}};

const createdES = [];
class MockEventSource {{
  constructor(url) {{
    this.url = url;
    this.listeners = {{}};
    this.closed = false;
    createdES.push(this);
  }}
  addEventListener(name, fn) {{
    (this.listeners[name] = this.listeners[name] || []).push(fn);
  }}
  emit(name, dataObj) {{
    const fns = this.listeners[name] || [];
    const ev = dataObj === undefined ? {{}} : {{ data: JSON.stringify(dataObj) }};
    fns.forEach(fn => fn(ev));
  }}
  close() {{
    this.closed = true;
  }}
}}

const wait = (ms) => new Promise(r => setTimeout(r, ms));

(async () => {{
  let pollCalls = 0;
  let scenario = "sse_ok";
  const api = {{
    async getSalonThread(poemId, jobId) {{
      pollCalls += 1;
      if (scenario === "init_idle") {{
        return {{ status: "success", poem_id: poemId, messages: [], memory_count: 1, pending: false, job_id: "", job_status: "idle", error_message: "" }};
      }}
      if (scenario === "sse_fallback") {{
        if (pollCalls === 1) {{
          return {{
            status: "success",
            poem_id: poemId,
            messages: [{{ role: "user", content: "这句如何？" }}],
            memory_count: 2,
            pending: true,
            job_id: "job_fb",
            job_status: "running",
            live_stage: "streaming",
            live_text: "轮询接力吐出前半句",
            live_thought_summary: "正在细品词句节奏"
          }};
        }}
        return {{
          status: "success",
          poem_id: poemId,
          messages: [
            {{ role: "user", content: "这句如何？" }},
            {{ role: "assistant", content: "轮询接力吐出前半句，再补上后半句。" }}
          ],
          memory_count: 3,
          pending: false,
          job_id: "job_fb",
          job_status: "done",
          error_message: ""
        }};
      }}
      return {{ status: "success", poem_id: poemId, messages: [], memory_count: 1, pending: false }};
    }},
    async postSalonChat(payload) {{
      if (scenario === "sse_ok") {{
        return {{
          status: "accepted",
          pending: true,
          job_id: "job_sse_1",
          stream_token: "tok_abc123",
          poem_id: payload.poem_id,
          messages: [{{ role: "user", content: payload.message }}],
          memory_count: 1
        }};
      }}
      if (scenario === "sse_fallback") {{
        return {{
          status: "accepted",
          pending: true,
          job_id: "job_fb",
          stream_token: "tok_fb",
          poem_id: payload.poem_id,
          messages: [{{ role: "user", content: payload.message }}],
          memory_count: 2
        }};
      }}
      if (scenario === "sse_server_err") {{
        return {{
          status: "accepted",
          pending: true,
          job_id: "job_err",
          stream_token: "tok_err",
          poem_id: payload.poem_id,
          messages: [{{ role: "user", content: payload.message }}],
          memory_count: 3
        }};
      }}
      throw new Error("unexpected");
    }}
  }};

  const ctrl = new SalonController(panel, api, {{
    EventSource: MockEventSource,
    pollIntervalMs: 15,
    slowHintDelayMs: 5000
  }});

  scenario = "init_idle";
  ctrl.onPoemChanged({{ id: "poem_01", dynasty: "唐代", author: "王维", title: "竹里馆" }});
  await wait(15);

  // 场景 1：SSE 实时思考中文摘要 -> 原地增量 delta -> done 落定
  scenario = "sse_ok";
  elMap.salonInput.value = "明月来相照妙在哪里？";
  await ctrl.sendChat();
  assert.strictEqual(createdES.length, 1, "should open EventSource when stream_token present");
  assert.ok(createdES[0].url.includes("token=tok_abc123"));
  assert.ok(createdES[0].url.includes("job_id=job_sse_1"));

  const userNodeBefore = elMap.salonMessagesList.children[0];
  const pendingNodeBefore = elMap.salonMessagesList.children[1];

  createdES[0].emit("thought", {{ stage: "thinking", thought_summary: "正在聚焦“明月来相照”的拟人意象。" }});
  assert.strictEqual(elMap.salonMessagesList.children[0], userNodeBefore, "must not recreate history nodes");
  assert.strictEqual(elMap.salonMessagesList.children[1], pendingNodeBefore, "must update streaming node in place");
  assert.ok(pendingNodeBefore.className.includes("is-thinking"));
  assert.ok(pendingNodeBefore.innerHTML.includes("正在聚焦“明月来相照”的拟人意象。"));
  assert.ok(!pendingNodeBefore.innerHTML.includes("salon-msg-body"), "thought-only stage hides placeholder body");

  createdES[0].emit("delta", {{ delta: "主人你看，", stage: "streaming" }});
  assert.ok(pendingNodeBefore.className.includes("is-streaming"));
  assert.ok(pendingNodeBefore.innerHTML.includes("主人你看，"));
  assert.ok(pendingNodeBefore.innerHTML.includes("salon-stream-cursor"));

  createdES[0].emit("delta", {{ delta: "那个“来”字把月亮写活啦！", stage: "streaming" }});
  assert.strictEqual(elMap.salonMessagesList.children[1], pendingNodeBefore);
  assert.ok(pendingNodeBefore.innerHTML.includes("主人你看，那个“来”字把月亮写活啦！"));

  createdES[0].emit("done", {{
    job_id: "job_sse_1",
    poem_id: "poem_01",
    messages: [
      {{ role: "user", content: "明月来相照妙在哪里？" }},
      {{ role: "assistant", content: "主人你看，那个“来”字把月亮写活啦！" }}
    ],
    memory_count: 2
  }});
  assert.strictEqual(createdES[0].closed, true, "EventSource should close on done");
  assert.strictEqual(ctrl.isBusy, false);
  assert.strictEqual(elMap.salonMemoryCount.textContent, "2");
  const finalMsgs = elMap.salonMessagesList.children.filter(c => c.className.includes("salon-msg"));
  assert.strictEqual(finalMsgs.length, 2);
  assert.ok(!finalMsgs[1].className.includes("is-pending"));
  assert.ok(!finalMsgs[1].innerHTML.includes("salon-stream-cursor"));

  // 场景 2：SSE 传输层断线 -> 自动关闭并无缝降级到轮询，轮询里 live_text 照常更新直至 done
  scenario = "sse_fallback";
  pollCalls = 0;
  ctrl.messages = [];
  elMap.salonInput.value = "这句如何？";
  await ctrl.sendChat();
  assert.strictEqual(createdES.length, 2);
  createdES[1].emit("error"); // 无 data，模拟断连
  assert.strictEqual(createdES[1].closed, true);
  await wait(22);
  const midPending = elMap.salonMessagesList.children.find(c => c.className.includes("is-pending"));
  assert.ok(midPending && midPending.innerHTML.includes("轮询接力吐出前半句"));
  await wait(45);
  assert.strictEqual(ctrl.isBusy, false);
  assert.strictEqual(ctrl.messages.length, 2);
  assert.ok(ctrl.messages[1].content.includes("再补上后半句"));

  // 场景 3：SSE 服务端显式错误事件 -> 恢复草稿与原消息
  scenario = "sse_server_err";
  ctrl.messages = [{{ role: "user", content: "旧话" }}];
  elMap.salonInput.value = "没发出去的新话";
  await ctrl.sendChat();
  assert.strictEqual(createdES.length, 3);
  createdES[2].emit("error", {{ message: "诗斋分身暂时打盹了" }});
  assert.strictEqual(createdES[2].closed, true);
  assert.strictEqual(ctrl.isBusy, false);
  assert.strictEqual(elMap.salonInput.value, "没发出去的新话");
  assert.strictEqual(ctrl.messages.length, 1);

  // 场景 4：流式中切诗 -> 立即关闭当前 EventSource
  scenario = "sse_ok";
  elMap.salonInput.value = "换诗前发一条";
  await ctrl.sendChat();
  const activeEs = createdES[3];
  assert.strictEqual(activeEs.closed, false);
  scenario = "init_idle";
  ctrl.onPoemChanged({{ id: "poem_02", dynasty: "北宋", author: "苏轼", title: "定风波" }});
  assert.strictEqual(activeEs.closed, true, "switching poems must close active EventSource");

  console.log("SALON_SSE_STREAMING_JS_OK");
}})();
"""
        proc = subprocess.run(
            [node_bin, "-e", script],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"Node SSE streaming test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("SALON_SSE_STREAMING_JS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
