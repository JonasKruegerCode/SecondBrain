import unittest

from second_brain.wiki.store import LINK_RE, prose_links


class Links(unittest.TestCase):
    def test_only_prose_targets(self) -> None:
        for source, expected in (
            ('[[one|label]] [[two]]', ['one', 'two']),
            ('`[[ignored]]` [[visible]]', ['visible']),
            ('<!-- [[hidden]] --> [[hidden]]\n[[page]]', ['page']),
            ('```py\n[[example]]\n```\n[[end]]', ['end']),
        ):
            with self.subTest(source=source):
                self.assertEqual(LINK_RE.findall(prose_links(source)), expected)
