from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from multiagent_utils import ProviderRequestError, consume_sse_response, describe_api_failure, is_retryable_provider_status, provider_request_error, responses_endpoint, responses_headers


class FakeSSEResponse:
    def __init__(self, lines: list[bytes]):
        self.lines = lines
        self.consumed = 0

    def iter_lines(self, decode_unicode: bool = False):
        for line in self.lines:
            self.consumed += 1
            yield line


class LlmResponsesTransportTests(unittest.TestCase):
    def test_responses_endpoint_accepts_v1_base_url(self):
        self.assertEqual(responses_endpoint({"base_url": "https://api.vip1129.cc/v1"}), "https://api.vip1129.cc/v1/responses")

    def test_responses_endpoint_does_not_duplicate_path(self):
        self.assertEqual(responses_endpoint({"base_url": "https://api.vip1129.cc/v1/responses"}), "https://api.vip1129.cc/v1/responses")

    def test_responses_headers_use_sse_accept_for_stream(self):
        headers = responses_headers("sk-test", stream=True)
        self.assertEqual(headers["Authorization"], "Bearer sk-test")
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["Accept"], "text/event-stream")

    def test_502_is_retryable_provider_failure(self):
        self.assertTrue(is_retryable_provider_status(502))
        self.assertIn("Retryable HTTP 502", describe_api_failure(502, "bad gateway", "agent", "direct"))

    def test_model_not_found_is_structured_non_retryable_failure(self):
        error = provider_request_error(404, "model_not_found", "agent", "direct")

        self.assertIsInstance(error, ProviderRequestError)
        self.assertEqual(error.status_code, 404)
        self.assertFalse(error.retryable)
        self.assertEqual(error.transport_name, "direct")

    def test_completed_event_stops_reading_stream(self):
        response = FakeSSEResponse(
            [
                b"event: response.completed",
                b'data: {"response":{"output_text":"done"}}',
                b"",
                b"event: heartbeat",
                b'data: {"ping":true}',
                b"",
            ]
        )

        parsed = consume_sse_response(response)

        self.assertEqual("done", parsed["completed_event"]["response"]["output_text"])
        self.assertEqual(3, response.consumed)

    def test_done_marker_stops_reading_stream(self):
        response = FakeSSEResponse([b"data: [DONE]", b"", b"data: ignored", b""])

        parsed = consume_sse_response(response)

        self.assertIsNone(parsed["completed_event"])
        self.assertEqual(2, response.consumed)

    def test_failed_event_stops_reading_stream(self):
        response = FakeSSEResponse(
            [
                b"event: response.failed",
                b'data: {"error":{"message":"failed"}}',
                b"",
                b"event: heartbeat",
                b'data: {"ping":true}',
                b"",
            ]
        )

        parsed = consume_sse_response(response)

        self.assertEqual("failed", parsed["failed_event"]["error"]["message"])
        self.assertEqual(3, response.consumed)


if __name__ == "__main__":
    unittest.main()
