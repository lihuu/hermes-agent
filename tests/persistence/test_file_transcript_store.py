import json

from agent.persistence.file_transcript_store import FileTranscriptStore


def test_append_to_transcript_writes_jsonl_lines(tmp_path):
    store = FileTranscriptStore(sessions_dir=tmp_path)

    store.append_to_transcript("sess-1", {"role": "user", "content": "hello"})
    store.append_to_transcript("sess-1", {"role": "assistant", "content": "hi"})

    lines = (tmp_path / "sess-1.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line) for line in lines] == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi"},
    ]


def test_rewrite_transcript_replaces_existing_file(tmp_path):
    store = FileTranscriptStore(sessions_dir=tmp_path)
    store.append_to_transcript("sess-1", {"role": "user", "content": "old"})

    store.rewrite_transcript("sess-1", [{"role": "assistant", "content": "new"}])

    assert store.load_transcript("sess-1") == [
        {"role": "assistant", "content": "new"}
    ]


def test_load_transcript_skips_corrupt_lines(tmp_path, caplog):
    path = tmp_path / "sess-1.jsonl"
    path.write_text(
        '{"role": "user", "content": "ok"}\n'
        'not-json\n'
        '{"role": "assistant", "content": "still ok"}\n',
        encoding="utf-8",
    )
    store = FileTranscriptStore(sessions_dir=tmp_path)

    assert store.load_transcript("sess-1") == [
        {"role": "user", "content": "ok"},
        {"role": "assistant", "content": "still ok"},
    ]


def test_load_transcript_returns_empty_list_for_missing_file(tmp_path):
    store = FileTranscriptStore(sessions_dir=tmp_path)

    assert store.load_transcript("missing") == []
