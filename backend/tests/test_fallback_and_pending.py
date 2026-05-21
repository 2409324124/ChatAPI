from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend.repositories.system_config import SystemConfigStore
from backend.services.fallback_client import FallbackChatClient
from backend.services.pending import PendingTurnRegistry


class FallbackClientTests(unittest.TestCase):
    def test_parse_chat_completion_text(self):
        result = FallbackChatClient.parse_chat_completion(
            {
                "model": "fallback-model",
                "choices": [
                    {"message": {"role": "assistant", "content": "hello from fallback"}}
                ],
            }
        )

        self.assertEqual(result.text, "hello from fallback")
        self.assertEqual(result.model, "fallback-model")

    def test_chat_completions_url_accepts_base_with_or_without_v1(self):
        without_v1 = FallbackChatClient(
            enabled=True,
            base_url="http://example.test",
            api_key="",
            model="m",
            timeout_seconds=1,
        )
        with_v1 = FallbackChatClient(
            enabled=True,
            base_url="http://example.test/v1",
            api_key="",
            model="m",
            timeout_seconds=1,
        )

        self.assertEqual(without_v1._chat_completions_url(), "http://example.test/v1/chat/completions")
        self.assertEqual(with_v1._chat_completions_url(), "http://example.test/v1/chat/completions")


class PendingRegistryTests(unittest.TestCase):
    def test_same_conversation_can_have_multiple_pending_turns_and_resolve_by_request_id(self):
        registry = PendingTurnRegistry()
        first = registry.register(
            conversation_id="conv_1",
            owner_id="owner_1",
            model="m",
            input_text="first",
        )
        second = registry.register(
            conversation_id="conv_1",
            owner_id="owner_1",
            model="m",
            input_text="second",
        )

        registry.add_draft(
            conversation_id="conv_1",
            owner_id="owner_1",
            chunk="second answer",
            request_id=second.request_id,
        )
        resolved = registry.resolve(
            conversation_id="conv_1",
            owner_id="owner_1",
            assistant_text="second answer",
            response_id="resp_second",
            request_id=second.request_id,
        )

        self.assertEqual(resolved.request_id, second.request_id)
        self.assertEqual(registry.get_by_conversation("conv_1").request_id, first.request_id)

    def test_legacy_conversation_lookup_uses_oldest_pending_turn(self):
        registry = PendingTurnRegistry()
        first = registry.register(conversation_id="conv_1", owner_id="owner_1", model="m", input_text="first")
        registry.register(conversation_id="conv_1", owner_id="owner_1", model="m", input_text="second")

        registry.add_draft(conversation_id="conv_1", owner_id="owner_1", chunk="first answer")

        self.assertEqual(first.draft_text, "first answer")

    def test_count_by_conversation_can_exclude_completed_request(self):
        registry = PendingTurnRegistry()
        first = registry.register(conversation_id="conv_1", owner_id="owner_1", model="m", input_text="first")
        registry.register(conversation_id="conv_1", owner_id="owner_1", model="m", input_text="second")

        self.assertEqual(registry.count_by_conversation("conv_1", exclude_request_id=first.request_id), 1)


class SystemConfigTests(unittest.TestCase):
    def test_snapshot_hides_fallback_api_key_and_reports_presence(self):
        settings = SimpleNamespace(
            fallback_enabled=False,
            fallback_base_url="",
            fallback_api_key="env-secret",
            fallback_model="",
            fallback_timeout_seconds=60,
            fallback_system_prompt="",
            human_wait_timeout_seconds=30,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            store = SystemConfigStore(Path(temp_dir) / "config.sqlite3")
            snapshot = store.get_system_config_snapshot(settings)

        self.assertNotIn("fallback_api_key", snapshot)
        self.assertTrue(snapshot["has_fallback_api_key"])

    def test_empty_fallback_api_key_update_preserves_existing_secret(self):
        settings = SimpleNamespace(
            fallback_enabled=False,
            fallback_base_url="",
            fallback_api_key="",
            fallback_model="",
            fallback_timeout_seconds=60,
            fallback_system_prompt="",
            human_wait_timeout_seconds=30,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            store = SystemConfigStore(Path(temp_dir) / "config.sqlite3")
            store.set_system_config("value.fallback_api_key", "stored-secret")

            snapshot = store.get_system_config_snapshot(settings)
            snapshot["fallback_api_key"] = ""
            store.update_system_config_snapshot(snapshot)

            self.assertEqual(store.get_system_config("value.fallback_api_key"), "stored-secret")


if __name__ == "__main__":
    unittest.main()
