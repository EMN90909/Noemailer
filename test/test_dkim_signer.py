# SPDX-License-Identifier: MIT OR Apache-2.0
import importlib.util
import shutil
import subprocess
import tempfile
import sys
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"runtime"))
from dkim_signer import sign
from smtp_transport import compose

def _has_dkimpy():
    spec = importlib.util.find_spec("dkim")
    if spec is None:
        return False
    import dkim
    return callable(getattr(dkim, "sign", None))

@unittest.skipUnless(_has_dkimpy() and shutil.which("openssl"),
                     "dkimpy and openssl required")
class DKIMTests(unittest.TestCase):
    def test_sign_verify_and_tamper(self):
        import dkim
        import base64
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"key.pem"
            subprocess.run(["openssl","genrsa","-out",str(p),"2048"],
                           check=True,capture_output=True,timeout=20)
            der=subprocess.check_output(["openssl","rsa","-in",str(p),"-pubout","-outform","DER"],
                                        stderr=subprocess.DEVNULL,timeout=20)
            m=compose("a@example.com","b@example.com",subject="hello",text="untampered")
            signed=sign(m,"example.com","test",p.read_bytes())
            def dns(name,timeout=5):
                self.assertEqual(name,b"test._domainkey.example.com.")
                return b"v=DKIM1; k=rsa; p="+base64.b64encode(der)
            self.assertTrue(dkim.verify(signed.data,dnsfunc=dns))
            self.assertFalse(dkim.verify(signed.data.replace(b"untampered",b"modified"),dnsfunc=dns))
            with self.assertRaises(ValueError):
                sign(m,"other.example","test",p.read_bytes())
