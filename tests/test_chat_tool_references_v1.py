import asyncio
import json
import shutil
import subprocess
from pathlib import Path

from app.broker import RequestBroker
from app.main import web_chat_delivery_text
from app.chat_tool_references_v1 import (
    apply_inline_citation_markers, extract_tool_references, normalize_tool_references, _canonical_reference_url,
)


def test_extracts_bounded_public_citations_from_supported_metadata_roots() -> None:
    metadata = {
        "content_references": [
            {
                "title": "Python library reference",
                "snippet": "Official language documentation",
                "ref_id": "turn0search0",
                "safe_urls": ["https://docs.python.org/3/library/"],
            },
            {"title": "Credential URL", "url": "https://user:secret@example.org/private"},
            {"title": "Loopback URL", "url": "https://127.0.0.1/private"},
            {"title": "Local URL", "url": "https://worker.local/private"},
            {"title": "Active URL", "url": "javascript:alert(1)"},
        ],
        "search_result_groups": [{
            "entries": [{
                "title": "Second source",
                "url": "https://example.org/reference",
                "citation_id": "turn0search1",
                "description": "A public source.",
            }],
        }],
        # Arbitrary metadata is deliberately not a citation source.
        "unrelated": {"url": "https://ignored.example.net/private"},
    }

    references = extract_tool_references(metadata)
    assert references == [
        {
            "url": "https://docs.python.org/3/library/",
            "title": "Python library reference",
            "id": "turn0search0",
            "snippet": "Official language documentation",
        },
        {
            "url": "https://example.org/reference",
            "title": "Second source",
            "id": "turn0search1",
            "snippet": "A public source.",
        },
    ]


def test_large_unrelated_search_metadata_does_not_starve_late_citation_annotations() -> None:
    metadata = {
        "search_result_groups": [
            {"results": [{"snippet": "x" * 420} for _ in range(16)]}
            for _ in range(32)
        ],
        "annotations": [{
            "type": "url_citation",
            "url_citation": {
                "url": "https://docs.example.org/large-metadata",
                "title": "Late annotation source",
                "ref_id": "turnLate0",
            },
        }],
    }
    assert len(json.dumps(metadata)) > 180_000
    assert extract_tool_references(metadata) == [{
        "url": "https://docs.example.org/large-metadata",
        "title": "Late annotation source",
        "snippet": "",
        "id": "turnLate0",
    }]


def test_normalizes_persisted_references_with_deduplication_and_bounds() -> None:
    references = normalize_tool_references([
        {"id": "turn0search0", "url": "https://example.org/a", "title": "  A\nSource  ", "snippet": "x" * 900},
        {"id": "turn0search0", "url": "https://example.org/duplicate", "title": "Duplicate"},
        {"url": "https://chatgpt.com/c/123456789012", "title": "Session"},
        {"url": "https://192.168.1.10/private", "title": "Private"},
        {"url": "javascript:alert(1)", "title": "Active"},
    ])

    assert len(references) == 1
    assert references[0]["title"] == "A Source"
    assert references[0]["id"] == "turn0search0"
    assert len(references[0]["snippet"]) == 420
    invalid_id = normalize_tool_references([{
        "id": "turn0search0<script>",
        "url": "https://example.org/source",
        "title": "Source",
    }])
    assert invalid_id == [{
        "url": "https://example.org/source",
        "title": "Source",
        "snippet": "",
    }]


def test_extracts_search_results_references_and_sources_roots() -> None:
    metadata = {
        "search_results": [{
            "title": "Search result",
            "url": "https://search.example.org/a",
        }],
        "references": [{
            "name": "Reference",
            "href": "https://docs.example.org/reference",
        }],
        "sources": [{
            "source_name": "Source",
            "safe_url": "https://source.example.org/item",
        }],
    }

    assert extract_tool_references(metadata) == [
        {
            "url": "https://docs.example.org/reference",
            "title": "Reference",
            "snippet": "",
        },
        {
            "url": "https://source.example.org/item",
            "title": "Source",
            "snippet": "",
        },
        {
            "url": "https://search.example.org/a",
            "title": "Search result",
            "snippet": "",
        },
    ]


def test_broker_extracts_forwarded_citation_roots_for_web_chat_mode() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("req_tool_refs_123", "worker-client")
        state.mode1_web_chat = True

        accepted = await broker.publish("req_tool_refs_123", {
            "type": "chat.tool.result",
            "tool_name": "browser.search",
            "call_id": "call-123",
            "result_id": "result-123",
            "status": "completed",
            "output": "Found sources",
            "metadata": {
                "search_results": [{
                    "title": "Search result",
                    "url": "https://search.example.org/a",
                    "citation_id": "turn0search0",
                }],
                "references": [{
                    "name": "Reference",
                    "href": "https://docs.example.org/reference",
                }],
                "sources": [{
                    "source_name": "Source",
                    "safe_url": "https://source.example.org/item",
                }],
            },
        })

        assert accepted is True
        event = await state.queue.get()
        assert event["references"] == [
            {
                "url": "https://docs.example.org/reference",
                "title": "Reference",
                "snippet": "",
            },
            {
                "url": "https://source.example.org/item",
                "title": "Source",
                "snippet": "",
            },
            {
                "url": "https://search.example.org/a",
                "title": "Search result",
                "snippet": "",
                "id": "turn0search0",
            },
        ]

    asyncio.run(scenario())


def test_broker_uses_explicit_references_when_tool_metadata_was_truncated() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("req_tool_refs_truncated", "worker-client")
        state.mode1_web_chat = True

        accepted = await broker.publish("req_tool_refs_truncated", {
            "type": "chat.tool.result",
            "tool_name": "browser.search",
            "call_id": "call-truncated",
            "result_id": "result-truncated",
            "status": "completed",
            "output": "Found sources",
            "metadata": {
                "truncated": True,
                "preview": "large unrelated metadata omitted",
            },
            "references": [{
                "url": "https://tool.example.org/source",
                "title": "Tool result source",
                "id": "turnTool0",
            }],
        })

        assert accepted is True
        event = await state.queue.get()
        assert event["references"] == [{
            "url": "https://tool.example.org/source",
            "title": "Tool result source",
            "snippet": "",
            "id": "turnTool0",
        }]

    asyncio.run(scenario())


def test_broker_merges_tool_references_into_the_final_web_chat_terminal() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("req_tool_refs_union", "worker-client")
        state.mode1_web_chat = True

        accepted = await broker.publish("req_tool_refs_union", {
            "type": "chat.tool.result",
            "tool_name": "browser.search",
            "call_id": "call-union",
            "result_id": "result-union",
            "status": "completed",
            "output": "Found sources",
            "metadata": {
                "citations": [{
                    "title": "Metadata source",
                    "url": "https://metadata.example.org/source",
                }],
            },
            "references": [{
                "title": "Worker-extracted source",
                "url": "https://worker.example.org/source",
                "id": "turnWorker0",
            }],
        })
        assert accepted is True
        tool_event = await state.queue.get()
        assert len(tool_event["references"]) == 2

        accepted = await broker.publish("req_tool_refs_union", {
            "type": "chat.completed",
            "text": "The answer includes two cited sources.",
            "diagnostics": {"native_citation_text_match": True},
        })
        assert accepted is True
        terminal = await state.queue.get()
        assert [item["url"] for item in terminal["references"]] == [
            "https://metadata.example.org/source",
            "https://worker.example.org/source",
        ]

    asyncio.run(scenario())


def test_web_chat_delivery_text_merges_terminal_metadata_and_explicit_references() -> None:
    text = "Read API docs"
    terminal = {
        "diagnostics": {"native_citation_text_match": True},
        "metadata": {
            "annotations": [{
                "type": "url_citation",
                "start_index": 0,
                "end_index": 4,
                "url_citation": {
                    "url": "https://api.example.org/",
                    "title": "API source",
                    "ref_id": "turnApi0",
                },
            }],
        },
        "references": [{
            "url": "https://docs.example.org/",
            "title": "Docs source",
            "id": "turnDocs0",
            "start_index": 5,
            "end_index": len(text),
        }],
    }

    delivered = web_chat_delivery_text(text, text, terminal)
    marker = chr(0xE200) + "cite" + chr(0xE202)
    assert delivered.count(marker) == 2
    assert "turnApi0" in delivered
    assert "turnDocs0" in delivered


def test_broker_does_not_forward_web_chat_citations_to_mode2_sdk_events() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("req_tool_refs_mode2", "worker-client")
        assert state.mode1_web_chat is False
        accepted = await broker.publish("req_tool_refs_mode2", {
            "type": "chat.tool.result",
            "tool_name": "browser.search",
            "call_id": "call-mode2",
            "status": "completed",
            "output": "Found sources",
            "metadata": {
                "search_results": [{
                    "title": "Search result",
                    "url": "https://search.example.org/a",
                    "citation_id": "turn0search0",
                }],
            },
        })
        assert accepted is True
        event = await state.queue.get()
        assert "references" not in event

    asyncio.run(scenario())



def test_extracts_responses_url_citation_annotations_and_nested_web_search_sources() -> None:
    metadata = {
        "annotations": [
            {
                "type": "url_citation",
                "start_index": 12,
                "end_index": 24,
                "url_citation": {
                    "url": "https://docs.python.org/3/library/",
                    "title": "Python library reference",
                    "ref_id": "turn0search42",
                },
            },
        ],
        "web_search_results": [
            {
                "source_title": "Python packaging guide",
                "link_url": "https://packaging.python.org/en/latest/",
                "source_ref": "turn0search43",
            },
        ],
        "unrelated": {
            "url": "https://private.example.net/not-a-source",
            "title": "Must not be forwarded",
        },
    }

    assert extract_tool_references(metadata) == [
        {
            "url": "https://docs.python.org/3/library/",
            "title": "Python library reference",
            "snippet": "",
            "id": "turn0search42",
            "start_index": 12,
            "end_index": 24,
        },
        {
            "url": "https://packaging.python.org/en/latest/",
            "title": "Python packaging guide",
            "snippet": "",
            "id": "turn0search43",
        },
    ]



def test_final_assistant_message_annotations_attach_to_canonical_terminal_for_web_chat() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("req_final_refs_123", "worker-client")
        state.mode1_web_chat = True

        accepted = await broker.publish("req_final_refs_123", {
            "type": "chat.completed",
            "text": "The API is documented here.",
            "metadata": {
                "annotations": [{
                    "type": "url_citation",
                    "start_index": 0,
                    "end_index": 26,
                    "url_citation": {
                        "url": "https://docs.example.org/api",
                        "title": "API reference",
                        "ref_id": "turn0search0",
                    },
                }],
            },
        })

        assert accepted is True
        event = await state.queue.get()
        assert event["type"] == "chat.completed"
        assert event["text"] == "The API is documented here."
        assert event["references"] == [{
            "url": "https://docs.example.org/api",
            "title": "API reference",
            "snippet": "",
            "id": "turn0search0",
            "start_index": 0,
            "end_index": 26,
        }]
        assert state.references == event["references"]
        assert state.terminal_event_type == "chat.completed"

    asyncio.run(scenario())


def test_final_assistant_message_annotations_are_not_exposed_to_mode2() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("req_final_refs_mode2", "worker-client")
        accepted = await broker.publish("req_final_refs_mode2", {
            "type": "chat.completed",
            "text": "Answer",
            "metadata": {
                "annotations": [{
                    "type": "url_citation",
                    "url_citation": {"url": "https://docs.example.org/api"},
                }],
            },
        })
        assert accepted is True
        event = await state.queue.get()
        assert event["type"] == "chat.completed"
        assert "references" not in event
        assert state.references == []

    asyncio.run(scenario())



def test_inline_citation_markers_use_utf16_offsets_and_preserve_multiple_mentions() -> None:
    text = "A😀BC and D"
    references = [
        {
            "id": "turn0search0",
            "url": "https://docs.example.org/api",
            "title": "API",
            "start_index": 1,
            "end_index": 3,
        },
        {
            "id": "turn0search0",
            "url": "https://docs.example.org/api",
            "title": "API",
            "start_index": 10,
            "end_index": 11,
        },
        {
            # This begins inside the emoji's UTF-16 surrogate pair and must
            # not produce a marker at an invalid Unicode boundary.
            "id": "turn0search1",
            "url": "https://docs.example.org/invalid",
            "title": "Invalid",
            "start_index": 2,
            "end_index": 3,
        },
    ]

    marker = "\uE200cite\uE202turn0search0\uE201"
    assert apply_inline_citation_markers(text, references) == (
        "A😀" + marker + "BC and D" + marker
    )
    already_marked = "A😀" + marker + "BC"
    assert apply_inline_citation_markers(already_marked, references) == already_marked


def test_live_reference_event_keeps_the_durable_sse_cursor() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("req_live_refs_cursor", "worker-client")
        state.mode1_web_chat = True
        accepted = await broker.publish("req_live_refs_cursor", {
            "type": "chat.references",
            "event_id": 17,
            "message_id": "assistant-final",
            "metadata": {
                "annotations": [{
                    "type": "url_citation",
                    "url_citation": {
                        "url": "https://docs.example.org/api",
                        "title": "API reference",
                        "ref_id": "turn0search0",
                    },
                }],
            },
        })
        assert accepted is True
        event = await state.queue.get()
        assert event["type"] == "chat.references"
        assert event["event_id"] == 17
        assert event["references"][0]["id"] == "turn0search0"

    asyncio.run(scenario())



def test_web_chat_delivery_text_requires_verified_exact_native_citation_spans() -> None:
    text = "Read the docs"
    terminal = {
        "diagnostics": {
            "native_citation_text_match": True,
            "response_boundary_prompt_echo_removed": False,
        },
        "metadata": {
            "annotations": [{
                "type": "url_citation",
                "start_index": 0,
                "end_index": len(text),
                "url_citation": {
                    "url": "https://docs.example.org/",
                    "title": "Documentation",
                    "ref_id": "turn0search0",
                },
            }],
        },
    }
    marker = "\uE200cite\uE202turn0search0\uE201"
    assert web_chat_delivery_text(text, text, terminal) == text + marker
    assert web_chat_delivery_text(text + " changed", text, terminal) == text + " changed"

    unverified = {
        **terminal,
        "diagnostics": {
            "native_citation_text_match": False,
            "response_boundary_prompt_echo_removed": False,
        },
    }
    assert web_chat_delivery_text(text, text, unverified) == text

    prompt_echo_removed = {
        **terminal,
        "diagnostics": {
            "native_citation_text_match": True,
            "response_boundary_prompt_echo_removed": True,
        },
    }
    assert web_chat_delivery_text(text, text, prompt_echo_removed) == text


def test_native_tool_stream_bridge_keeps_references_from_oversized_metadata() -> None:
    node = shutil.which("node")
    if node is None:
        return
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [node, "tests/native_tool_stream_references_v63.mjs"],
        cwd=root, check=False, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "native-tool-stream-bounded-citations-passed" in result.stdout



def test_extracts_and_preserves_more_than_eight_citations_in_source_order():
    metadata = {
        "content_references": [
            {
                "ref_id": f"turnSource{index}",
                "title": f"Source {index + 1}",
                "snippet": f"Description {index + 1}",
                "url": f"https://source-{index:02d}.example.org/reference/{index}",
            }
            for index in range(32)
        ],
    }
    references = extract_tool_references(metadata)
    assert len(references) == 32
    assert references[0]["id"] == "turnSource0"
    assert references[7]["id"] == "turnSource7"
    assert references[-1]["id"] == "turnSource31"
    assert len(normalize_tool_references(references + references[:4])) == 32


def test_direct_reference_roots_are_not_starved_by_deep_search_result_payloads():
    def deep_search_payload():
        return {
            "noise": [
                [{"value": "unrelated"} for _ in range(32)]
                for _ in range(32)
            ],
        }

    metadata = {
        "search_results": [deep_search_payload(), deep_search_payload()],
        "references": [{
            "name": "Late citation root",
            "href": "https://docs.example.org/late-root",
            "ref_id": "turnLateRoot",
        }],
        "web_search_results": [{
            "source_title": "Web search citation",
            "link_url": "https://search.example.org/web-result",
            "source_ref": "turnWebResult",
        }],
    }
    assert extract_tool_references(metadata) == [
        {
            "url": "https://docs.example.org/late-root",
            "title": "Late citation root",
            "snippet": "",
            "id": "turnLateRoot",
        },
        {
            "url": "https://search.example.org/web-result",
            "title": "Web search citation",
            "snippet": "",
            "id": "turnWebResult",
        },
    ]



def test_source_chip_popover_is_operable_and_dismissible():
    import subprocess

    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "tests/native_citation_popover_v1.mjs"],
        cwd=root, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_same_canonical_source_merges_ids_and_preserves_each_inline_range():
    references = normalize_tool_references([
        {"id": "turn0search0", "url": "https://example.org/source?utm_source=chatgpt",
         "title": "Example source", "start_index": 0, "end_index": 5},
        {"id": "turn0search1", "url": "https://example.org/source?utm_medium=web",
         "title": "Example source duplicate", "start_index": 6, "end_index": 10},
    ])
    assert len(references) == 1
    assert references[0]["id"] == "turn0search0"
    assert references[0]["ids"] == ["turn0search0", "turn0search1"]
    assert references[0]["ranges"] == [
        {"id": "turn0search0", "start_index": 0, "end_index": 5},
        {"id": "turn0search1", "start_index": 6, "end_index": 10},
    ]
    marked = apply_inline_citation_markers("Alpha Beta", references)
    assert marked == "Alpha\uE200cite\uE202turn0search0\uE201 Beta\uE200cite\uE202turn0search1\uE201"



def test_duplicate_canonical_source_prefers_later_real_title_and_keeps_snippet():
    references = normalize_tool_references([
        {
            "id": "turnTitle0",
            "url": "https://example.org/source?utm_source=chat",
            "snippet": "Useful source summary",
        },
        {
            "id": "turnTitle1",
            "url": "https://example.org/source?utm_medium=web",
            "title": "Human-readable source title",
        },
    ])
    assert len(references) == 1
    assert references[0]["title"] == "Human-readable source title"
    assert references[0]["snippet"] == "Useful source summary"
    assert references[0]["ids"] == ["turnTitle0", "turnTitle1"]


def test_reference_url_canonicalization_respects_scheme_default_ports():
    assert _canonical_reference_url("https://example.org:443/source") == _canonical_reference_url("https://example.org/source")
    assert _canonical_reference_url("http://example.org:80/source") == _canonical_reference_url("http://example.org/source")
    assert _canonical_reference_url("http://example.org:443/source") != _canonical_reference_url("http://example.org/source")
    assert _canonical_reference_url("https://example.org/source") != _canonical_reference_url("http://example.org/source")

    # Public tool references intentionally allow HTTPS only. Canonicalization
    # still distinguishes schemes internally, while the public normalizer drops HTTP.
    references = normalize_tool_references([
        {"id": "turnHttpsDefault", "url": "https://example.org:443/source"},
        {"id": "turnHttpsNoPort", "url": "https://example.org/source"},
        {"id": "turnHttp443", "url": "http://example.org:443/source"},
        {"id": "turnHttpDefault", "url": "http://example.org/source"},
        {"id": "turnHttp80", "url": "http://example.org:80/source"},
    ])
    assert len(references) == 1
    assert references[0]["ids"] == ["turnHttpsDefault", "turnHttpsNoPort"]
