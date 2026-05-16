from agent.persistence.composite_transcript_store import CompositeTranscriptStore


class PrimaryStore:
    def __init__(self):
        self.messages = {}
        self.appended = []
        self.replaced = []

    def append_message(self, session_id, role, content=None, **kwargs):
        message = {"role": role, "content": content}
        message.update(kwargs)
        self.messages.setdefault(session_id, []).append(message)
        self.appended.append((session_id, message))
        return len(self.messages[session_id])

    def replace_messages(self, session_id, messages):
        self.messages[session_id] = list(messages)
        self.replaced.append((session_id, list(messages)))

    def get_messages_as_conversation(self, session_id):
        return list(self.messages.get(session_id, []))


class MirrorStore:
    def __init__(self):
        self.messages = {}
        self.appended = []
        self.rewritten = []

    def append_to_transcript(self, session_id, message):
        self.messages.setdefault(session_id, []).append(dict(message))
        self.appended.append((session_id, dict(message)))

    def rewrite_transcript(self, session_id, messages):
        self.messages[session_id] = list(messages)
        self.rewritten.append((session_id, list(messages)))

    def load_transcript(self, session_id):
        return list(self.messages.get(session_id, []))


def test_append_message_writes_primary_and_mirror():
    primary = PrimaryStore()
    mirror = MirrorStore()
    store = CompositeTranscriptStore(primary_store=primary, mirror_store=mirror)

    store.append_message("sess-1", {"role": "user", "content": "hello"})

    assert primary.get_messages_as_conversation("sess-1") == [
        {"role": "user", "content": "hello"}
    ]
    assert mirror.load_transcript("sess-1") == [
        {"role": "user", "content": "hello"}
    ]


def test_append_message_can_skip_primary_for_agent_persisted_messages():
    primary = PrimaryStore()
    mirror = MirrorStore()
    store = CompositeTranscriptStore(primary_store=primary, mirror_store=mirror)

    store.append_message(
        "sess-1",
        {"role": "assistant", "content": "already in primary"},
        skip_primary=True,
    )

    assert primary.get_messages_as_conversation("sess-1") == []
    assert mirror.load_transcript("sess-1") == [
        {"role": "assistant", "content": "already in primary"}
    ]


def test_load_messages_returns_mirror_when_mirror_has_more_history():
    primary = PrimaryStore()
    mirror = MirrorStore()
    primary.messages["sess-1"] = [{"role": "assistant", "content": "new"}]
    mirror.messages["sess-1"] = [
        {"role": "user", "content": "old"},
        {"role": "assistant", "content": "new"},
    ]
    store = CompositeTranscriptStore(primary_store=primary, mirror_store=mirror)

    assert store.load_messages("sess-1") == mirror.messages["sess-1"]


def test_load_messages_prefers_primary_when_lengths_are_equal():
    primary = PrimaryStore()
    mirror = MirrorStore()
    primary.messages["sess-1"] = [{"role": "assistant", "content": "primary"}]
    mirror.messages["sess-1"] = [{"role": "assistant", "content": "mirror"}]
    store = CompositeTranscriptStore(primary_store=primary, mirror_store=mirror)

    assert store.load_messages("sess-1") == primary.messages["sess-1"]


def test_load_messages_can_disable_longer_mirror_preference():
    primary = PrimaryStore()
    mirror = MirrorStore()
    primary.messages["sess-1"] = [{"role": "assistant", "content": "primary"}]
    mirror.messages["sess-1"] = [
        {"role": "user", "content": "old"},
        {"role": "assistant", "content": "mirror"},
    ]
    store = CompositeTranscriptStore(
        primary_store=primary,
        mirror_store=mirror,
        prefer_longer_mirror=False,
    )

    assert store.load_messages("sess-1") == primary.messages["sess-1"]


def test_replace_messages_rewrites_primary_then_mirror():
    primary = PrimaryStore()
    mirror = MirrorStore()
    store = CompositeTranscriptStore(primary_store=primary, mirror_store=mirror)
    replacement = [{"role": "user", "content": "edited"}]

    store.replace_messages("sess-1", replacement)

    assert primary.replaced == [("sess-1", replacement)]
    assert mirror.rewritten == [("sess-1", replacement)]
