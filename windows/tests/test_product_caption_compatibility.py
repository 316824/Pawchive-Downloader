"""The visible product rename must not rewrite source or user identities."""
import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication, QWidget
from ui_i18n import COPY, LANGUAGES, PRODUCT_CAPTION_ALIASES, t
from window_chrome import WindowChrome


class ProductCaptionCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def test_legacy_and_current_product_keys_show_xphos_in_all_languages(self):
        for legacy, current in PRODUCT_CAPTION_ALIASES.items():
            self.assertIn(legacy, COPY)
            for language in LANGUAGES:
                with self.subTest(source=legacy, language=language):
                    translated = t(language, legacy)
                    self.assertIn('XphOS', translated)
                    self.assertNotIn('Pawchive', translated)
                    self.assertEqual(translated, t(language, current))
            self.assertEqual(t('简体中文', legacy), current)
            self.assertEqual(t('unknown language', legacy), current)

    def test_source_name_and_arbitrary_content_are_preserved(self):
        source_caption = '请输入画师数字 ID 或完整的 Pawchive 画师链接。'
        for language in LANGUAGES:
            self.assertIn('Pawchive', t(language, source_caption))
            for content in ('Pawchive', 'Pawchive artist',
                            'https://pawchive.pw/fanbox/user/3439325'):
                self.assertEqual(t(language, content), content)

    def test_required_update_body_uses_current_product_name(self):
        body = t('English', '此版本需要更新后才能继续使用，请下载新版本或退出软件。')
        self.assertIn('XphOS', body)
        self.assertNotIn('Pawchive', body)

    def test_blank_window_captions_use_current_brand_without_touching_custom_titles(self):
        window = QWidget()
        try:
            chrome = WindowChrome(window)
            self.assertEqual(chrome.title.text(), 'XphOS')
            chrome.set_title('')
            self.assertEqual(chrome.title.text(), 'XphOS')
            chrome.set_title('Pawchive artist')
            self.assertEqual(chrome.title.text(), 'Pawchive artist')
        finally:
            window.close()
            window.deleteLater()


if __name__ == '__main__':
    unittest.main()
