#!/bin/bash
# Postgres 集成测试方案
# 用法: bash scripts/test_postgres_integration.sh

set -e

DB_URL="postgresql://localhost/hermes"
export HERMES_DATABASE_URL="$DB_URL"

echo "========================================="
echo " Postgres 集成测试"
echo " Database: $DB_URL"
echo "========================================="
echo ""

# ------------------------------------------------------------------
# 阶段 1: 基础连接
# ------------------------------------------------------------------
echo "[1/7] 基础连接测试"
.venv/bin/python -c "
from hermes_state import SessionDB
db = SessionDB()
assert type(db._backend).__name__ == 'PostgresBackend', 'Backend 应该是 PostgresBackend'
print('  ✓ 连接成功，后端类型正确')
"

# ------------------------------------------------------------------
# 阶段 2: Session 生命周期
# ------------------------------------------------------------------
echo "[2/7] Session 生命周期"
.venv/bin/python -c "
from hermes_state import SessionDB
db = SessionDB()

# 创建
sid = db.create_session('integration-test', source='cli', model='claude-4')
assert sid == 'integration-test'

# 查询
s = db.get_session(sid)
assert s['source'] == 'cli'
assert s['model'] == 'claude-4'

# 更新
db.update_session_model(sid, 'claude-4-opus')
assert db.get_session(sid)['model'] == 'claude-4-opus'

# 结束 + 重开
db.end_session(sid, 'test_end')
assert db.get_session(sid)['ended_at'] is not None
db.reopen_session(sid)
assert db.get_session(sid)['ended_at'] is None

# 标题
db.set_session_title(sid, '集成测试 Session')
assert db.get_session_title(sid) == '集成测试 Session'

# 归档
db.set_session_archived(sid, True)
assert db.get_session(sid)['archived'] == 1
db.set_session_archived(sid, False)

# 删除
assert db.delete_session(sid) == True
assert db.get_session(sid) is None

print('  ✓ 创建/查询/更新/结束/重开/标题/归档/删除 全部通过')
"

# ------------------------------------------------------------------
# 阶段 3: 消息存储
# ------------------------------------------------------------------
echo "[3/7] 消息存储"
.venv/bin/python -c "
from hermes_state import SessionDB
db = SessionDB()

db.create_session('msg-test', source='cli')

# 追加消息
id1 = db.append_message('msg-test', role='user', content='你好')
id2 = db.append_message('msg-test', role='assistant', content='你好！有什么可以帮你的？')
id3 = db.append_message('msg-test', role='user', content='帮我写个 Python 脚本')
id4 = db.append_message('msg-test', role='assistant', content=None,
    tool_calls=[{'id': 'call_1', 'function': {'name': 'write_file', 'arguments': '{\"path\": \"test.py\"}'}}])
id5 = db.append_message('msg-test', role='tool', content='File written', tool_name='write_file', tool_call_id='call_1')

# 读取
msgs = db.get_messages('msg-test')
assert len(msgs) == 5, f'期望 5 条消息，实际 {len(msgs)}'
assert msgs[0]['content'] == '你好'
assert msgs[3]['tool_calls'] is not None

# 消息计数
assert db.message_count('msg-test') == 5
assert db.get_session('msg-test')['tool_call_count'] == 1

# 替换消息
db.replace_messages('msg-test', [
    {'role': 'user', 'content': '替换后的消息'},
])
assert len(db.get_messages('msg-test')) == 1
assert db.get_messages('msg-test')[0]['content'] == '替换后的消息'

# 清空
db.clear_messages('msg-test')
assert db.get_messages('msg-test') == []

db.delete_session('msg-test')
print('  ✓ 追加/读取/替换/清空/工具调用 全部通过')
"

# ------------------------------------------------------------------
# 阶段 4: Rewind (回退)
# ------------------------------------------------------------------
echo "[4/7] Rewind 回退"
.venv/bin/python -c "
from hermes_state import SessionDB
db = SessionDB()

db.create_session('rewind-test', source='cli')
db.append_message('rewind-test', role='user', content='msg1')
db.append_message('rewind-test', role='assistant', content='reply1')
mid = db.append_message('rewind-test', role='user', content='msg2')

# 回退到 msg2
result = db.rewind_to_message('rewind-test', mid)
assert result['rewound_count'] == 1
assert len(db.get_messages('rewind-test')) == 2

# 恢复
count = db.restore_rewound('rewind-test', mid)
assert count == 1
assert len(db.get_messages('rewind-test')) == 3

db.delete_session('rewind-test')
print('  ✓ 回退/恢复 通过')
"

# ------------------------------------------------------------------
# 阶段 5: 全文搜索
# ------------------------------------------------------------------
echo "[5/7] 全文搜索"
.venv/bin/python -c "
from hermes_state import SessionDB
import time
db = SessionDB()

db.create_session('search-test', source='cli')
db.append_message('search-test', role='user', content='How to build a Minecraft modpack with NeoForge')
db.append_message('search-test', role='assistant', content='I will help you scaffold the modpack repository')
time.sleep(0.5)  # 等待 tsvector 更新

# 基本搜索
results = db.search_messages('modpack')
assert len(results) >= 1, '搜索 modpack 应该有结果'
print(f'  ✓ 搜索 \"modpack\" 返回 {len(results)} 条结果')

# 无结果搜索
results = db.search_messages('xyz_nonexistent_abc')
assert len(results) == 0
print('  ✓ 不存在的关键词返回空')

db.delete_session('search-test')
"

# ------------------------------------------------------------------
# 阶段 6: Meta KV 存储 + Handoff
# ------------------------------------------------------------------
echo "[6/7] Meta KV + Handoff"
.venv/bin/python -c "
from hermes_state import SessionDB
db = SessionDB()

# Meta
db.set_meta('integration_test_key', 'hello_pg')
assert db.get_meta('integration_test_key') == 'hello_pg'
db.set_meta('integration_test_key', 'updated')
assert db.get_meta('integration_test_key') == 'updated'
print('  ✓ Meta KV 读写通过')

# Handoff
db.create_session('handoff-test', source='cli')
assert db.request_handoff('handoff-test', 'telegram') == True
state = db.get_handoff_state('handoff-test')
assert state['state'] == 'pending'
assert db.claim_handoff('handoff-test') == True
assert db.get_handoff_state('handoff-test')['state'] == 'running'
db.complete_handoff('handoff-test')
assert db.get_handoff_state('handoff-test')['state'] == 'completed'
print('  ✓ Handoff 流程通过')

db.delete_session('handoff-test')
"

# ------------------------------------------------------------------
# 阶段 7: 并发安全
# ------------------------------------------------------------------
echo "[7/7] 并发写入"
.venv/bin/python -c "
import threading
from hermes_state import SessionDB

db = SessionDB()
db.create_session('concurrent-test', source='cli')

errors = []
def write_messages(start, count):
    try:
        for i in range(count):
            db.append_message('concurrent-test', role='user', content=f'msg_{start}_{i}')
    except Exception as e:
        errors.append(e)

threads = [threading.Thread(target=write_messages, args=(i*100, 20)) for i in range(4)]
for t in threads:
    t.start()
for t in threads:
    t.join()

assert len(errors) == 0, f'并发写入出错: {errors}'
count = db.message_count('concurrent-test')
assert count == 80, f'期望 80 条消息，实际 {count}'
print(f'  ✓ 4 线程并发写入 {count} 条消息，零错误')

db.delete_session('concurrent-test')
"

echo ""
echo "========================================="
echo " 全部测试通过 ✓"
echo "========================================="
