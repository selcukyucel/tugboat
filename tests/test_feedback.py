import unittest
from unittest import mock

from tugboat import feedback


class FeedbackTests(unittest.TestCase):
    def test_opens_the_feedback_forms(self):
        with mock.patch.object(feedback.webbrowser, "open", return_value=True) as opened:
            message = feedback.open_feedback()

        opened.assert_called_once_with(feedback.FEEDBACK_URL)
        self.assertIn("Opened", message)
        self.assertIn(feedback.FEEDBACK_URL, message)

    def test_prints_the_link_when_no_browser_is_available(self):
        with mock.patch.object(feedback.webbrowser, "open", return_value=False):
            message = feedback.open_feedback()

        self.assertIn("Open", message)
        self.assertIn(feedback.FEEDBACK_URL, message)

    def test_prints_the_link_when_browser_open_fails(self):
        with mock.patch.object(feedback.webbrowser, "open", side_effect=feedback.webbrowser.Error("no browser")):
            message = feedback.open_feedback()

        self.assertIn(feedback.FEEDBACK_URL, message)


if __name__ == "__main__":
    unittest.main()
