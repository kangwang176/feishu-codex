"""Ephemeral identity, real Windows sockets, no trust store changes."""
import ssl
import socket
from contextlib import closing
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from http.client import HTTPSConnection,HTTPConnection,HTTPException

from feishu_codex import local_tls
from feishu_codex.console_web import WebServer,Console


class LoopbackTests(TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root=Path(d.name)
        bot=SimpleNamespace(root=self.root,bridge=None,work=self.root)
        self.panel=Console(bot,lambda:False)
        self.cert,key=local_tls.issue()
        local_tls.write_profile(self.root/local_tls.PROFILE,self.cert,key)
        self.tls=local_tls.context(self.root)
        self.client=ssl.create_default_context(cadata=self.cert.public_bytes(
            local_tls.serialization.Encoding.PEM).decode())

    def serve(self,port=0):
        web=WebServer(self.panel,port=port,tls=self.tls,fallback=True)
        self.addCleanup(web.close)
        return web

    def test_collision_auto_and_exact_origin(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1",0))
            busy.listen(1)
            port=busy.getsockname()[1]
            web=self.serve(port)
            self.assertNotEqual(web.server_port,port)
            self.assertEqual(web.server_address[0],"127.0.0.1")
            self.assertEqual(web.origin,"https://"+web.host)
            with patch("feishu_codex.console_web.os.startfile") as launch:
                web.open()
                launch.assert_called_once_with(web.origin+"/")
            for scheme,want in [("https",200),("http",403)]:
                with closing(HTTPSConnection(web.host,context=self.client,timeout=3)) as c:
                    c.request("POST","/api/access/status","{}",{"Content-Type":"application/json",
                              "Origin":scheme+"://"+web.host})
                    r=c.getresponse()
                    self.assertEqual(r.status,want)
                    r.read()
            self.assertEqual(busy.getsockname()[1],port)

    def test_plaintext_block_and_handshake_does_not_block_accept(self):
        web=self.serve()
        with socket.create_connection(web.server_address,timeout=2):
            with closing(HTTPSConnection(web.host,context=self.client,timeout=3)) as c:
                c.request("GET","/")
                self.assertEqual(c.getresponse().status,200)
        with self.assertRaises((OSError,HTTPException)),closing(HTTPConnection(web.host,timeout=3)) as c:
            c.request("GET","/")
            c.getresponse()

    def test_invalid_identity_cannot_fall_back(self):
        path=self.root/local_tls.PROFILE
        self.assertNotIn(b"PRIVATE KEY",path.read_bytes())
        path.write_bytes(b"corrupt")
        with self.assertRaises((OSError,ValueError)):
            local_tls.context(self.root)

    def test_no_prior_http_authority(self):
        from feishu_codex.browser_access import Access
        old=Access(self.root)
        old.save({"a":{}})
        self.assertFalse(self.serve().access.authorized("a"))
