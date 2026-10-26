import json
from agents.tool_conversation import RoundResult
from providers.base import ToolCall
from tests.test_chat_router import client, db, project_id, token  # noqa: F401
from tests.test_chat_tool_loop import ScriptedAgent
import zipfile
import pytest


def test_uploaded_text_is_read_before_proposal_and_needs_approval(client, project_id):
    session = client.post('/api/chat/sessions', json={'project_id': project_id, 'mode': 'chat'}).json()['session_id']
    uploaded = client.post(f'/api/chat/sessions/{session}/attachments', files={'file': ('人物.md', '林舟是港口的守灯人。'.encode())}).json()
    operation = 'GET /api/chat/sessions/{session_id}/attachments/{attachment_id}/text'
    class AttachmentAgent(ScriptedAgent):
        def __init__(self):
            super().__init__([])
            self.index = 0
        def render_system_prompt(self, variables):
            return '分析附件。'
        def call_round(self, *, system_prompt, messages, allow_tools=True):
            self.index += 1
            if self.index == 1:
                name, arguments = 'discover_operations', {'operation': operation}
            elif self.index == 2:
                name, arguments = 'read_workspace', {'operation': operation, 'path': {'session_id': session, 'attachment_id': uploaded['attachment_id']}, 'reason': '读取作者上传的正文'}
            else:
                assert '林舟是港口的守灯人' in messages[-1]['content']
                name, arguments = 'propose_settings', {'items': [{'asset_type': 'character', 'name': '林舟', 'content': '林舟是港口的守灯人。', 'rationale': '附件《人物.md》原文'}]}
            return RoundResult(text="", tool_calls=[ToolCall(str(self.index), name, json.dumps(arguments, ensure_ascii=False))])
    client.app.state.chat_agent_factory.build_tool_conversation = lambda: AttachmentAgent()
    response = client.post(f'/api/chat/sessions/{session}/agentic', json={'content': '分析附件并提出设定', 'requested_action': 'prose'})
    assert response.status_code == 200, response.text
    cards = response.json()['cards']
    assert cards and cards[0]['requires_confirmation']
    request_id = cards[0]['request_id']
    assert client.app.state.db.query_scalar('SELECT status FROM chat_action_requests WHERE request_id=?', (request_id,)) == 'pending'
    assert client.post('/api/chat/actions/execute', json={'request_id': request_id}).json()['status'] != 'completed'
    assert client.post(f'/api/chat/actions/{request_id}/confirm').status_code == 200
    assert client.post('/api/chat/actions/execute', json={'request_id': request_id}).json()['status'] == 'completed'


def test_attachment_pagination_and_session_isolation(client, project_id):
    session = client.post('/api/chat/sessions', json={'project_id': project_id, 'mode': 'chat'}).json()['session_id']
    other = client.post('/api/chat/sessions', json={'project_id': project_id, 'mode': 'chat'}).json()['session_id']
    uploaded = client.post(f'/api/chat/sessions/{session}/attachments', files={'file': ('大纲.txt', '甲乙丙丁'.encode())}).json()['attachment_id']
    endpoint = f'/api/chat/sessions/{session}/attachments/{uploaded}/text'
    assert client.get(endpoint, params={'limit': 2}).json()['next_offset'] == 2
    assert client.get(endpoint, params={'offset': 2}).json()['text'] == '丙丁'
    assert client.get(f'/api/chat/sessions/{other}/attachments/{uploaded}/text').status_code == 404


def test_word_and_legacy_text_parsing(tmp_path):
    from services.assistant_attachment_text import read_attachment_text
    text_file = tmp_path / '人物.txt'
    text_file.write_bytes('林舟是守灯人。'.encode('gb18030'))
    assert read_attachment_text(text_file) == '林舟是守灯人。'
    word_file = tmp_path / '大纲.docx'
    with zipfile.ZipFile(word_file, 'w') as archive:
        archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>第一卷</w:t></w:r></w:p><w:p><w:r><w:t>守灯人出海。</w:t></w:r></w:p></w:body></w:document>')
    assert read_attachment_text(word_file) == '第一卷\n守灯人出海。'
    text_file.write_text('', encoding='utf-8')
    with pytest.raises(ValueError, match='没有可读取'):
        read_attachment_text(text_file)


def test_pdf_text_parsing(tmp_path):
    from services.assistant_attachment_text import read_attachment_text
    stream = b'BT /F1 12 Tf 20 50 Td (Harbor keeper) Tj ET'
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
               b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
               b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
               b'<< /Length ' + str(len(stream)).encode() + b' >>\nstream\n' + stream + b'\nendstream']
    data = b'%PDF-1.4\n'
    offsets = [0]
    for index, body in enumerate(objects, 1):
        offsets.append(len(data))
        data += f'{index} 0 obj\n'.encode() + body + b'\nendobj\n'
    xref = len(data)
    data += b'xref\n0 6\n0000000000 65535 f \n' + b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets[1:])
    data += f'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF'.encode()
    path = tmp_path / 'outline.pdf'
    path.write_bytes(data)
    assert 'Harbor keeper' in read_attachment_text(path)
