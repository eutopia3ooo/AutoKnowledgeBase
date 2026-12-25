"""The compact release must work with paths unrelated to the development checkout."""
from pathlib import Path
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

SOURCE=Path(__file__).resolve().parents[1]


class DistributionTests(unittest.TestCase):
    def test_archived_application(self):
        with tempfile.TemporaryDirectory(prefix="akb 新版本 ") as directory:
            base=Path(directory).resolve()
            dev=base/"checkout"
            metadata=json.loads((SOURCE/"manifest.json").read_bytes())
            version=metadata["version"]
            for name in [*metadata["files"],"manifest.json","tools/build_release.py","tools/README.release.md.in"]:
                target=dev/name
                target.parent.mkdir(exist_ok=True,parents=True)
                shutil.copyfile(SOURCE/name,target)
            (dev/"运行选项.json").write_text('{"private":"unpublished"}',encoding="utf-8")
            (dev/"输入").mkdir()
            (dev/"输入/example.pdf").write_bytes(b"not a PDF")
            def call(where,*args):
                p=subprocess.run([sys.executable,"-B","-E","-S","-X","utf8",str(where/args[0]),*args[1:]],
                                 cwd=base,capture_output=True,encoding="utf-8",timeout=60)
                self.assertEqual(p.returncode,0,p.stderr or p.stdout)
                return p.stdout
            call(dev,"tools/build_release.py")
            with ZipFile(dev/f"dist/auto-knowledge-base-v{version}.zip") as z:
                self.assertIsNone(z.testzip())
                self.assertEqual(len(z.namelist()),len(metadata["files"])+1)
                self.assertTrue(all(n.startswith(f"AutoKnowledgeBase-v{version}/") and ".." not in n.split("/")
                                    for n in z.namelist()))
                z.extractall(base)
            app=base/f"AutoKnowledgeBase-v{version}"
            root={"app","docs","deploy.py","README.md","AGENTS.md"}
            def cli(*args):
                return json.loads(call(app,*args))
            self.assertTrue(cli("deploy.py","plan")["enhancement_offer"]["needs_confirmation"])
            self.assertEqual({p.name for p in app.iterdir()},root)
            self.assertTrue((app/"docs/操作.md").exists())
            self.assertEqual((app/"docs/LICENSE").read_bytes(), (SOURCE/"LICENSE").read_bytes())
            readme = (app/"README.md").read_text("utf-8")
            self.assertIn("](docs/LICENSE)", readme)
            self.assertIn("AGPL-3.0-only", readme)
            self.assertTrue((app/"app/manifest.json").exists())
            self.assertIn("app/kb.py verify",(app/"AGENTS.md").read_text("utf-8"))
            self.assertTrue(cli("app/kb.py","doctor")["package"]["passed"])
            self.assertEqual(cli("deploy.py","--prepare-only","--offline")["counts"]["received"],0)
            self.assertEqual({p.name for p in app.iterdir()},root|{"data","输入","预输入"})
            self.assertTrue((app/"data/运行选项.json").exists())
            (app/"输入/仅主库/观测.txt").write_text("木桥附近\n\n巡查员在青石码头观测到两艘小船。",encoding="utf-8")
            (app/"预输入/线索.txt").write_text("查找关于船只监测的综述",encoding="utf-8")
            cli("app/kb.py","scan")
            self.assertEqual(len(cli("app/kb.py","queue")["items"]),1)
            self.assertEqual(cli("app/kb.py","search","青石码头")["total"],1)
            self.assertTrue(cli("app/kb.py","verify")["library"]["passed"])
            self.assertFalse(cli("app/adapters/launch.py","--dry-run")["missing"])
            self.assertFalse(cli("app/adapters/dsh/launch.py","--dry-run")["missing"])


if __name__=='__main__':
    unittest.main()
