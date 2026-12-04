import sys,unittest
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import ota_update
import update_checker

class RebrandAssetsTests(unittest.TestCase):
    def test_new_and_legacy_assets_use_the_same_official_repository(self):
        for name in ('XphOS-Windows-x64.exe','XphOS.exe','PawchiveDownloader-Windows-x64.exe'):
            url='https://github.com/316824/Pawchive-Downloader/releases/download/v1.5/'+name
            asset=SimpleNamespace(name=name,url=url)
            package,_=ota_update._choose_package(SimpleNamespace(tag='v1.5',assets=[asset]))
            self.assertEqual(package.name,name)
            self.assertIsNotNone(update_checker.safe_asset_url(url,'v1.5',name))
        self.assertIsNone(update_checker.safe_asset_url('https://github.com/evil/XphOS/releases/download/v1.5/XphOS.exe','v1.5','XphOS.exe'))

    def test_short_product_name_is_preferred_when_legacy_assets_are_also_present(self):
        assets=[SimpleNamespace(name=name,url='https://github.com/316824/Pawchive-Downloader/releases/download/v1.5/'+name)
                for name in ('PawchiveDownloader-Windows-x64.exe','XphOS-Windows-x64.exe','XphOS.zip','XphOS.exe')]
        package,_=ota_update._choose_package(SimpleNamespace(tag='v1.5',assets=assets))
        self.assertEqual(package.name,'XphOS.exe')

if __name__=='__main__':unittest.main()
