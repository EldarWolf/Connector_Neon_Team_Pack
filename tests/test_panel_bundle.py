"""The offline panel must include each local tab exactly once."""
from pathlib import Path
import unittest

from connector_neon.panel import ui


class PanelBundleTests(unittest.TestCase):
    def test_all_panel_scripts_are_inlined_once(self):
        files = list(Path(ui.__file__).parent.glob('*.js'))
        self.assertCountEqual([p.stem for p in files], ui._MODULES)
        html = ui.render_panel_html(campaign_title='Фодлан', protagonist_name='Айден')
        self.assertNotRegex(html, r'__[A-Z0-9_]+_JS__')
        script = html.split('<script>', 1)[1].split('</script>', 1)[0]
        for path in files:
            with self.subTest(module=path.name):
                self.assertEqual(script.count(path.read_text(encoding='utf-8')), 1)
