"""Check Encode conversation identity across turns and task changes."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.runtime.encode_chat import ChatClient, chat_task_path, exchange_encode_chat, mcp_chat_client_key, read_chat_record
from src.runtime.encode_chat_protocol import _ChatProcess


class EncodeChatTests(unittest.TestCase):
    def test_connected_client_resolves_to_its_conversation_adapter(self):
        self.assertEqual(mcp_chat_client_key('codex-mcp-client'), 'chatgpt')
        self.assertEqual(mcp_chat_client_key('Cursor'), 'cursor')
        self.assertEqual(mcp_chat_client_key('other.client', 'GitHub Copilot CLI'), 'vscode')
        self.assertEqual(mcp_chat_client_key('unknown'), '')

    def test_acp_allows_only_the_injected_encode_server_for_the_active_session(self):
        process = _ChatProcess.__new__(_ChatProcess)
        process.encode_session_id = 'encode_test'
        replies = []
        process.write = replies.append
        for request_id, (session_id, kind, title) in enumerate((
            ('encode_test', 'other', 'bluraysubtitle-get_encode_context: get_encode_context'),
            ('different_session', 'other', 'bluraysubtitle-get_encode_context: get_encode_context'),
            ('encode_test', 'execute', 'bluraysubtitle-get_encode_context: run shell'),
            ('encode_test', 'other', 'unrelated-get_encode_context: get_encode_context'),
        )):
            process.handle_event({'method': 'session/request_permission', 'id': request_id, 'params': {
                'sessionId': session_id, 'toolCall': {'kind': kind, 'title': title},
                'options': [{'kind': 'allow_always', 'optionId': 'always'}, {'kind': 'allow_once', 'optionId': 'once'}],
            }})
        self.assertEqual(replies[0]['result']['outcome'], {'outcome': 'selected', 'optionId': 'once'})
        self.assertEqual([reply['result']['outcome'] for reply in replies[1:]], [{'outcome': 'cancelled'}] * 3)

    def test_follow_up_reuses_the_conversation_and_a_video_starts_its_own(self):
        with TemporaryDirectory() as folder:
            directory = Path(folder)
            source = ('bdmv', str(directory / 'disc'), False)
            project = chat_task_path(directory, source, None, 'design', 'opencode')
            video = chat_task_path(directory, source, ('sp', '00001.mpls'), 'design', 'opencode')
            starting_ids = []
            history = {}

            def conversation(_command, _directory, _env, _bridge, chat_id, prompt, ready, answer, _cancelled):
                starting_ids.append(chat_id)
                chat_id = chat_id or f'ses_{len(history) + 1}'
                messages = history.setdefault(chat_id, [])
                ready(chat_id, messages)
                reply = f'Reply to {prompt}'
                messages.extend((('user', prompt), ('assistant', reply)))
                answer([reply])

            with patch('src.runtime.encode_chat.prepare_encode_mcp_configuration', return_value={}), patch(
                'src.runtime.encode_chat.acp_conversation', side_effect=conversation,
            ):
                client = ChatClient('opencode', ('opencode', 'acp'))
                for path, prompt in ((project, 'Design'), (project, 'Refine'), (video, 'Design the SP')):
                    exchange_encode_chat(client, directory, path, prompt, '', lambda: False, lambda _record: None)

            self.assertEqual(starting_ids, ['', 'ses_1', ''])
            self.assertEqual(read_chat_record(project).messages, tuple(history['ses_1']))
            self.assertEqual(read_chat_record(video).messages, tuple(history['ses_2']))

    def test_binding_an_unavailable_conversation_preserves_the_last_binding(self):
        with TemporaryDirectory() as folder:
            directory = Path(folder)
            path = chat_task_path(directory, ('remux', folder, True), None, 'recommend', 'opencode')
            client = ChatClient('opencode', ('opencode', 'acp'))
            history = [('user', 'Compare settings'), ('assistant', 'Keep the current bit depth')]

            def conversation(_command, _directory, _env, _bridge, chat_id, prompt, ready, _answer, _cancelled):
                self.assertIsNone(prompt)
                if chat_id == 'ses_missing':
                    raise RuntimeError('Unknown session')
                ready(chat_id, history)

            with patch('src.runtime.encode_chat.acp_conversation', side_effect=conversation):
                exchange_encode_chat(client, directory, path, None, 'ses_existing', lambda: False, lambda _record: None)
                with self.assertRaisesRegex(RuntimeError, 'Unknown session'):
                    exchange_encode_chat(client, directory, path, None, 'ses_missing', lambda: False, lambda _record: None)

            self.assertEqual(read_chat_record(path).chat_id, 'ses_existing')
            self.assertEqual(read_chat_record(path).messages, tuple(history))
