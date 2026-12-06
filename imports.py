"""Read supported upload types in memory, with no archive extraction or HTML execution."""
import io
import json
import re
import zipfile
from pathlib import PurePosixPath
from xml.etree import ElementTree

from legacy_import import active_messages

LIMIT = 100 * 1024 * 1024
TEXT_TYPES = {'.txt', '.md'}
HEADINGS = re.compile(r'(?im)^\s*(?:#{1,4}\s*)?(?:\*\*)?(user|you|用户|你|assistant|chatgpt|助手)(?:\*\*)?\s*(?:[:：]\s*|$)')


def turns(messages):
    user = ''
    for message in messages:
        if message['role'] == 'user':
            user = message['text']
        elif message['role'] == 'assistant':
            yield {'id': message.get('id', ''), 'prompt': user, 'answer': message['text']}


def text_turns(text):
    markers = list(HEADINGS.finditer(text))
    if not markers:
        return [{'id': f'document-{i}', 'prompt': '', 'answer': start}
                for i, start in enumerate(text_chunks(text))]
    return list(turns({
        'role': 'user' if match[1].lower() in {'user', 'you', '用户', '你'} else 'assistant',
        'text': text[match.end():markers[i+1].start() if i+1 < len(markers) else len(text)].strip(),
    } for i, match in enumerate(markers)))


def text_chunks(text):
    current = ''
    for paragraph in re.split(r'\n\s*\n', text):
        for start in range(0, len(paragraph), 12_000):
            piece = paragraph[start:start + 12_000]
            if current and len(current) + len(piece) > 22_000:
                yield current
                current = ''
            current += ('\n\n' if current else '') + piece
    if current.strip():
        yield current


def json_rows(raw):
    data = json.loads(raw)
    if isinstance(data, dict) and 'mapping' in data:
        data = [data]
    if not isinstance(data, list) or (data and not any(isinstance(row, dict) and 'mapping' in row for row in data)):
        raise ValueError('需要 ChatGPT 对话 JSON')
    for row in data:
        try:
            source = row.get('conversation_id') or row.get('id')
            if not isinstance(source, str) or not source or len(source) > 120:
                raise ValueError()
            yield 'chat:' + source, list(turns(active_messages(row)))
        except (AttributeError, TypeError, ValueError):
            yield None, []


def read_member(archive, item):
    if item.file_size > LIMIT:
        raise ValueError('解压后的文件超过 100 MiB')
    with archive.open(item) as stream:
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError('解压后的文件超过 100 MiB')
    return data


def import_rows(name, raw):
    suffix = PurePosixPath(name).suffix.lower()
    if suffix == '.json':
        yield from json_rows(raw)
    elif suffix in ('.zip', '.docx'):
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if suffix == '.docx':
                item = archive.getinfo('word/document.xml')
                if item.file_size > 16 * 1024 * 1024:
                    raise ValueError('Word XML 超过 16 MiB')
                xml = read_member(archive, item)
                if re.search(br'<!\s*(?:DOCTYPE|ENTITY)', xml, re.I) or b'\x00' in xml:
                    raise ValueError('不支持此 Word XML 编码或声明')
                root = ElementTree.fromstring(xml)
                ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
                text = '\n'.join(''.join(t.text or '' for t in p.findall('.//w:t', ns)) for p in root.findall('.//w:p', ns))
                yield None, text_turns(text)
                return
            items = [item for item in archive.infolist() if re.fullmatch(r'conversations(?:[-_]\d+)?\.json', PurePosixPath(item.filename).name)]
            if not items or sum(item.file_size for item in items) > LIMIT:
                raise ValueError('ZIP 需包含 conversations*.json，解压后的对话总量上限为 100 MiB')
            for item in items:
                yield from json_rows(read_member(archive, item))
    elif suffix in TEXT_TYPES:
        yield None, text_turns(raw.decode('utf-8-sig'))
    else:
        raise ValueError('支持 ChatGPT ZIP、JSON、Word DOCX、Markdown 和 TXT')
