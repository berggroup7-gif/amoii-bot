import unittest
from tlink import LinkError, parse_link, parse_embed

class TestLinks(unittest.TestCase):
    def ok(self, s, u, i, single=False):
        p = parse_link(s); self.assertEqual((p.username, p.msg_id, p.single), (u, i, single))
    def err(self, s, code):
        with self.assertRaises(LinkError) as c: parse_link(s)
        self.assertEqual(c.exception.code, code)
    def test_valid(self):
        self.ok("https://t.me/durov/400", "durov", 400)
        self.ok("lihat ni t.me/durov/400?single", "durov", 400, True)
        self.ok("https://telegram.me/some_chan/12?single=1", "some_chan", 12, True)
        self.ok("https://t.me/s/durov/400", "durov", 400)
        self.ok("https://t.me/somegroup/5/77", "somegroup", 77)
    def test_rejected(self):
        self.err("https://t.me/c/123456789/10", "private")
        self.err("https://t.me/+AbCdEf123", "invite")
        self.err("https://t.me/joinchat/AbCdEf", "invite")
        self.err("https://t.me/durov", "invalid")
        self.err("https://t.me/durov/abc", "invalid")
        self.err("https://t.me/addstickers/foo", "invalid")
        self.err("hello", "invalid")
    def test_embed(self):
        page = ('<div class="tgme_widget_message_text js-message_text" dir="auto">Hi &amp; <b>bye</b><br/>x</div>'
                "<a class=\"tgme_widget_message_photo_wrap 1\" style=\"width:1px;background-image:url('https://cdn.example/p.jpg')\"></a>"
                '<video src="https://cdn.example/v.mp4" class="tgme_widget_message_video"></video>')
        pc = parse_embed(page)
        self.assertEqual(pc.text, "Hi & bye\nx")
        self.assertEqual(pc.photos, ["https://cdn.example/p.jpg"])
        self.assertEqual(pc.videos, ["https://cdn.example/v.mp4"])
        self.assertEqual(parse_embed('<div class="tgme_widget_message_error">Post not found</div>').error, "not_found")



from tlink import parse_batch

class TestBatch(unittest.TestCase):
    def test_range(self):
        b = parse_batch("https://t.me/durov/1-1000")
        self.assertEqual((b.username, b.start, b.end, b.total), ("durov", 1, 1000, 1000))
        b = parse_batch("t.me/durov/50 - 10")
        self.assertEqual((b.start, b.end), (10, 50))
    def test_two_links(self):
        b = parse_batch("https://t.me/somechan/5\nhttps://t.me/somechan/9")
        self.assertEqual((b.username, b.start, b.end), ("somechan", 5, 9))
        b = parse_batch("/batch https://t.me/somechan/90 https://t.me/somechan/3")
        self.assertEqual((b.start, b.end), (3, 90))
    def test_not_batch(self):
        self.assertIsNone(parse_batch("https://t.me/durov/400"))
        self.assertIsNone(parse_batch("hello"))
    def test_batch_errors(self):
        for s, code in [("https://t.me/c/123/1-10", "private"),
                        ("https://t.me/a_chan/1 https://t.me/b_chan/5", "mismatch"),
                        ("/batch", "batch_usage"),
                        ("/batch https://t.me/durov/1", "batch_usage"),
                        ("https://t.me/c/1/2 https://t.me/c/1/9", "private")]:
            with self.assertRaises(LinkError) as c: parse_batch(s)
            self.assertEqual(c.exception.code, code, s)


if __name__ == "__main__":
    unittest.main()
