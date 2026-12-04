"""Repeated overlay paints reuse scaling without changing crop/mask pixels."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PySide6.QtGui import QColor,QPixmap
from PySide6.QtWidgets import QApplication
from background_ui import BackgroundLayer


class BackgroundScaleCacheTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def test_cached_size_background_and_dpi_keys_refresh_but_mask_does_not_rescale(self):
        layer=BackgroundLayer();layer.resize(600,400)
        source=QPixmap(1200,800);source.fill(QColor('red'))
        layer.set_background(source,20)
        first=layer._background_for_size().cacheKey()
        for _ in range(100):self.assertEqual(layer._background_for_size().cacheKey(),first)
        layer.set_background(source,80)
        self.assertEqual(layer._background_for_size().cacheKey(),first)
        layer.resize(500,400)
        resized=layer._background_for_size().cacheKey();self.assertNotEqual(resized,first)
        replacement=QPixmap(1200,800);replacement.fill(QColor('blue'))
        layer.set_background(replacement,80)
        blue=layer._background_for_size();self.assertNotEqual(blue.cacheKey(),resized)
        self.assertEqual(blue.toImage().pixelColor(0,0),QColor('blue'))
        with patch.object(layer,'devicePixelRatioF',return_value=1.5):
            self.assertNotEqual(layer._background_for_size().cacheKey(),blue.cacheKey())
        layer.clear_background()
        self.assertTrue(layer._scaled_background.isNull());self.assertIsNone(layer._scaled_background_key)
        layer.close();layer.deleteLater()


if __name__=='__main__':unittest.main()
