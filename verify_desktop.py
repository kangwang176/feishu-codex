"""Offline checks with disposable credentials. Never touch the user's profile."""
from pathlib import Path
import secrets
import tempfile
import bot
import vault


def verify():
    app, secret, uid = "cli_test", secrets.token_hex(20), "first"
    assert bot.auth_status(bot.ObtainAccessTokenException("",21001,"")) == "policy"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "test.dpapi"
        original = vars(bot).copy()
        calls = []
        try:
            bot.app, bot.pin = app, secrets.token_hex(8)
            bot.client = None
            bot.check_reply_auth = lambda client: None
            bot.ask = lambda text, state: calls.append(text) or "answer"
            bot.reply = lambda mid, answer: calls.append(mid)
            bot.notify = lambda event: None
            class Messages:
                def __init__(self, *items):
                    self.items = iter(items)
                def get(self):
                    return next(self.items)

            def simulate(messages, *args):
                bot.jobs = Messages(*messages)
                try:
                    bot.worker(*args)
                except StopIteration:
                    pass

            simulate([("other","bad","wrong"),(uid,"ok",bot.pin)], None,
                     lambda owner: vault.save(path, app, secret, owner))
            assert calls == ["ok"]
            assert secret.encode() not in path.read_bytes()
            settings = vault.load(path)
            assert settings == (app, secret, uid)
            old_pin, bot.pin = bot.pin, ""
            simulate([("other","bad",old_pin),("other","bad","hello"),
                      (uid,"good","hello")],settings[2])
            assert calls == ["ok","hello","good"]
            path.write_bytes(path.read_bytes()[:12])
            try:
                vault.load(path)
            except OSError:
                pass
            else:
                raise AssertionError("Damaged profile accepted")
        finally:
            for name in ("app","pin","ask","reply","notify","jobs","client","check_reply_auth"):
                if name in original:
                    setattr(bot,name,original[name])
                else:
                    vars(bot).pop(name,None)
