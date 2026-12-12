import unittest
from unittest.mock import Mock, patch

from axiom.services import youtube
from axiom.services.errors import ServiceError


def response(status, payload):
    result = Mock(status_code=status)
    result.json.return_value = payload
    return result


class YouTubeIngestionTests(unittest.TestCase):
    def test_provider_waits_for_native_transcript_job(self):
        chunks = [{"text": "Example from the lecture", "offset": 2400}]
        with (
            patch.object(youtube.requests, "get", side_effect=[
                response(202, {"jobId": "job-123"}),
                response(200, {"status": "active"}),
                response(200, {"status": "completed", "content": chunks}),
            ]) as get,
            patch.object(youtube.time, "sleep"),
        ):
            transcript = youtube._try_supadata_key("fixture-key", "Rl0ludWTLxs")

        self.assertEqual(transcript["content"], chunks)
        self.assertEqual(get.call_args_list[0].args, (youtube.TRANSCRIPT_URL,))
        self.assertEqual(get.call_args_list[0].kwargs["params"], {
            "url": "https://www.youtube.com/watch?v=Rl0ludWTLxs", "mode": "native",
        })
        self.assertEqual([call.args[0] for call in get.call_args_list[1:]],
                         [f"{youtube.TRANSCRIPT_URL}/job-123"] * 2)

    def test_unavailable_transcript_is_a_terminal_error(self):
        with patch.object(youtube.requests, "get", return_value=response(206, {"error": "transcript-unavailable"})):
            with self.assertRaises(ServiceError) as error:
                youtube.prepare_youtube("Rl0ludWTLxs", "fixture-key", "owner", "", "unused")
        self.assertEqual((error.exception.status, error.exception.code), (422, "youtube_no_transcript"))

    def test_provider_job_timeout_does_not_submit_another_transcript(self):
        with (
            patch.object(youtube, "TRANSCRIPT_WAIT_SECONDS", 0),
            patch.object(youtube.requests, "get", return_value=response(202, {"jobId": "job-123"})) as get,
        ):
            with self.assertRaises(ServiceError) as error:
                youtube.prepare_youtube("Rl0ludWTLxs", "fixture-key", "owner", "", "unused")
        self.assertEqual((error.exception.status, error.exception.code), (422, "youtube_transcript_incomplete"))
        get.assert_called_once()
