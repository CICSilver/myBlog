import unittest
from pathlib import Path

from app import create_app
from app.auth import ADMIN_SESSION_KEY
import app.routes as routes_module


class StubWritingDbHelper:
    def get_all_categories(self):
        return [{"name": "随笔", "num": 3}, {"name": "游记", "num": 1}]


class WritingDeskDesignTest(unittest.TestCase):
    def setUp(self):
        self.project_root = Path(__file__).resolve().parents[1]
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.original_db_helper = routes_module.dbHelper
        routes_module.dbHelper = StubWritingDbHelper()

    def tearDown(self):
        routes_module.dbHelper = self.original_db_helper

    def _get_edit_html(self):
        with self.app.test_client() as client:
            with client.session_transaction() as flask_session:
                flask_session[ADMIN_SESSION_KEY] = True
            response = client.get("/edit")
            self.assertEqual(response.status_code, 200)
            return response.get_data(as_text=True)

    def test_writing_page_renders_plan_a_manuscript_desk_and_header(self):
        html = self._get_edit_html()

        self.assertIn("css/writing.css", html)
        self.assertIn("案头", html)
        self.assertIn("落墨成稿，封存待阅。", html)
        self.assertIn('class="seal-submit-button submit-button"', html)
        self.assertIn('class="cover-photo-mount"', html)
        self.assertIn('id="slug-pill-trigger"', html)
        self.assertIn('id="writing-proof-sheet"', html)

    def test_writing_page_exposes_view_index_tabs_and_specimen_panel(self):
        html = self._get_edit_html()

        for mode in ("write", "split", "proof"):
            self.assertIn(f'data-writing-mode="{mode}"', html)

        self.assertIn('id="specimen-toggle-btn"', html)
        self.assertIn('id="writing-specimen-panel"', html)
        self.assertIn("版式样张", html)
        self.assertIn("中文段首空两格", html)
        self.assertIn("暖金渐变分割线", html)
        self.assertIn("深木代码块", html)
        self.assertIn("单回车直接换行", html)
        self.assertIn("insertSpecimenIntoEditor", html)

    def test_writing_css_aligns_page_width_and_dark_editor_dialogs(self):
        css = (self.project_root / "static" / "css" / "writing.css").read_text(encoding="utf-8")

        self.assertIn("width: min(1240px, calc(100% - 32px));", css)
        self.assertIn(".edit-page .editormd-dialog", css)
        self.assertIn(".edit-page .editor-stage .editormd-preview-container pre.prettyprint", css)
        self.assertIn(".writing-specimen-panel", css)
        self.assertIn(".cover-photo-mount", css)


if __name__ == "__main__":
    unittest.main()
