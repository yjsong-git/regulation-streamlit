"""Local HWPX/PDF ingestion. Outputs one reviewable JSON manifest per version."""
import argparse
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import unicodedata
import zipfile

from defusedxml.ElementTree import fromstring

ARTICLE = re.compile(r'^제\s*(\d+)\s*조(?:\s*의\s*(\d+))?(?=\s*[（(]|\s*[<〈]?\s*삭제|\s*$)')
LEVEL = re.compile(r'^제\s*\d+\s*(장|절)(?:\s|$)')
SUPPLEMENT = re.compile(r'^부\s*칙(?=\s|[<〈(（]|$)')
APPENDIX = re.compile(r'^[\[【<〈]?\s*별\s*(표|지)(?:\s*제)?\s*(\d+)?(?:\s*호|\s*서식|[\]】>〉]|\s|$)')
QA_QUESTION = re.compile(
    r'^\s*(?:Q\s*\d*\s*[.．:：)]\s*(?:질의사항\s*[:：]\s*)?|(?:질문|질의사항)\s*[:：]\s*)',
    re.IGNORECASE | re.MULTILINE,
)
QA_ANSWER = re.compile(
    r'^\s*(?:A\s*\d*\s*[.．:：)]\s*(?:답변\s*[:：]\s*)?|답변\s*[:：]\s*)',
    re.IGNORECASE | re.MULTILINE,
)
QA_REFERENCE = re.compile(r'^(?:관련\s*규정\s*[:：]|[「『<]해외사무소)', re.MULTILINE)
TOPIC = re.compile(r'^(?:[1-9]\.\s*(?:해외사무소|각종\s+양식)|[가-하]\.\s+|[□☐]\s*|\[(?:해외사무소|자산취득신청서|별지))')
REFERENCE = re.compile(r'「([^」\n]+)」(?:\s*(제\s*\d+\s*[장절조](?:\s*의\s*\d+)?(?:\s*제\s*\d+\s*[항호])*))?|<([^>\n]+?제\s*\d+\s*조[^>\n]*)>')
LIMIT = re.compile(r'(?:(?:US\$|USD|미화|\$)\s*[\d,.]+(?:\s*(?:달러|불))?|(?:매월|익월)\s*\d+\s*일(?:까지)?|[\d,.]+\s*(?:만원|원|개월|시간|년|일|회|%|㎞|km))(?:\s*(?:이내|이상|이하|초과|미만|까지))?')
MAX_UPLOAD = 32 * 1024 * 1024
MAX_XML = 64 * 1024 * 1024


def normalized(text):
    return unicodedata.normalize('NFC', text).replace('\xa0', ' ').replace('\u200b', '').strip()


def tag(node):
    return node.tag.rsplit('}', 1)[-1]


def children(node, name):
    return (child for child in node if tag(child) == name)


def container_text(node):
    if tag(node) == 't':
        return (node.text or '') + ''.join(
            {'lineBreak': '\n', 'tab': '\t'}.get(tag(child), '') + (child.tail or '')
            for child in node
        )
    if tag(node) in {'header', 'footer', 'tbl', 'footNote', 'endNote'}:
        return ''
    return ''.join(map(container_text, node))


def table_rows(table):
    rows = []
    for row in children(table, 'tr'):
        cells = []
        for cell in children(row, 'tc'):
            address = next(children(cell, 'cellAddr'), None)
            span = next(children(cell, 'cellSpan'), None)
            cells.append({
                'text': '\n'.join(normalized(container_text(p)) for p in cell.iter() if tag(p) == 'p'),
                'address': dict(address.attrib) if address is not None else {},
                'span': dict(span.attrib) if span is not None else {},
                'tables': [table_rows(nested) for sub in children(cell, 'subList')
                           for p in children(sub, 'p') for run in children(p, 'run')
                           for nested in children(run, 'tbl')],
            })
        rows.append(cells)
    return rows


def render_rows(rows):
    return '\n'.join(' | '.join(
        cell['text'].replace('\n', ' / ') +
        ''.join(' {\n' + render_rows(nested) + '\n}' for nested in cell['tables'])
        for cell in row
    ) for row in rows)


def hwpx_blocks(path):
    with zipfile.ZipFile(path) as archive:
        sections = [(int(match[1]), info) for info in archive.infolist()
                    if (match := re.fullmatch(r'Contents/section(\d+)\.xml', info.filename))]
        if not sections or len({number for number, _ in sections}) != len(sections):
            raise ValueError('HWPX sections missing or duplicated')
        if sum(info.file_size for _, info in sections) > MAX_XML:
            raise ValueError('HWPX XML size limit exceeded')
        for _, info in sorted(sections, key=lambda pair: pair[0]):
            root = fromstring(archive.read(info))
            for index, paragraph in enumerate(children(root, 'p'), 1):
                source = {'section_xml': info.filename, 'paragraph': index}
                text = normalized(container_text(paragraph))
                if text:
                    yield {'type': 'paragraph', 'text': text, 'source': source}
                for index, node in enumerate(paragraph_controls(paragraph), 1):
                    name = tag(node)
                    if name == 'tbl':
                        rows = table_rows(node)
                        yield {'type': 'table', 'text': render_rows(rows), 'rows': rows,
                               'source': {**source, 'control': index}}
                    else:
                        yield {'type': 'note', 'text': '\n'.join(
                            normalized(container_text(p)) for p in node.iter() if tag(p) == 'p'),
                            'source': {**source, 'control': index}}


def paragraph_controls(node):
    for child in node:
        name = tag(child)
        if name in {'tbl', 'footNote', 'endNote'}:
            yield child
        elif name not in {'header', 'footer'}:
            yield from paragraph_controls(child)


def pdf_blocks(path, warnings):
    import pymupdf

    with pymupdf.open(path) as document:
        if not document.is_pdf or document.needs_pass or len(document) > 1000:
            raise ValueError('Unsupported, encrypted, or oversized PDF')
        for page in document:
            lines = []
            for block in page.get_text('dict', sort=True, flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)['blocks']:
                for line in block.get('lines', []):
                    text = normalized(''.join(span['text'] for span in line['spans']))
                    if text:
                        lines.append({'type': 'paragraph', 'text': text, 'source': {
                            'page': page.number + 1, 'bbox': line['bbox']}})
            if not lines:
                warnings.append(f'PDF page {page.number + 1}: text layer empty, OCR review required')
            yield from lines


def split_qa(content):
    question_marker = QA_QUESTION.match(content)
    if not question_marker:
        return None
    answer_marker = QA_ANSWER.search(content, question_marker.end())
    if not answer_marker:
        return None
    question = content[question_marker.end():answer_marker.start()].strip()
    answer = content[answer_marker.end():].strip()
    # Numbered topic labels sometimes precede the next Q marker in the source.
    answer = re.sub(r'(?<=\.)\s*\n\d+\)\s+[^\n]+$', '', answer).strip()
    references = ""
    if reference := QA_REFERENCE.search(answer):
        references = answer[reference.start():].strip()
        answer = answer[:reference.start()].strip()
        # The next FAQ topic can be printed immediately after the reference.
        references = re.sub(r'\n\d+[.)]\s+[^\n]+$', '', references).strip()
    if not question or not answer:
        return None
    return {"question": question, "answer": answer, "references": references}


def chunk_blocks(blocks, kind, doc_id, version_id):
    chunks, buffer = [], []
    chapter = section = None
    key, chunk_type = 'preamble', 'preamble'
    used = {}

    def flush():
        if not buffer:
            return
        content = '\n'.join(block['text'] for block in buffer)
        occurrence = used.get(key, 0) + 1
        used[key] = occurrence
        logical_key = key if occurrence == 1 else f'{key}#{occurrence}'
        pages = [b['source']['page'] for b in buffer if 'page' in b['source']]
        metadata = {
            'chapter': chapter, 'section': section,
            'article_no': key if chunk_type == 'article' else None,
            'heading': buffer[0]['text'].splitlines()[0],
            'page_start': min(pages) if pages else None,
            'page_end': max(pages) if pages else None,
            'references': [{'title': title or None, 'locator': locator or None, 'raw': raw or None}
                           for title, locator, raw in dict.fromkeys(REFERENCE.findall(content))],
            'key_limits': list(dict.fromkeys(LIMIT.findall(content))),
            'mentioned_roles': [role for role in ('사무소장', '금전출납담당자', '파견직원', '코디네이터', '현지직원', '본부')
                                if role in content],
        }
        qa = split_qa(content) if chunk_type == 'qa' else None
        if qa:
            metadata['qa'] = qa
        chunks.append({'chunk_id': f'{doc_id}/{version_id}/{logical_key}',
                       'logical_key': logical_key, 'type': chunk_type, 'content': content,
                       'content_hash': digest(json.dumps([chapter, section, [
                           {k: v for k, v in b.items() if k != 'source'} for b in buffer]],
                           ensure_ascii=False, sort_keys=True).encode()),
                       'metadata': metadata, 'blocks': buffer.copy()})
        buffer.clear()

    for block in blocks:
        line = block['text'].split('\n', 1)[0]
        if block['type'] != 'paragraph':
            buffer.append(block)
            continue
        if kind == 'regulation':
            if level := LEVEL.match(line):
                flush()
                if level[1] == '장':
                    chapter, section = line, None
                else:
                    section = line
                key, chunk_type = re.sub(r'\s+', '', line), 'heading'
            elif SUPPLEMENT.match(line):
                flush()
                chapter = section = None
                key, chunk_type = re.sub(r'\s+', '', line), 'supplement'
            elif (appendix := APPENDIX.match(line)) and (
                line.startswith(('[', '【', '<', '〈')) or
                not re.search(r'(?:와|과|의|에|을|를|은|는| 참조)\s*', line[appendix.end():][:3])
            ):
                flush()
                chapter = section = None
                key, chunk_type = '별' + appendix[1] + (appendix[2] or '') if appendix[2] else re.sub(r'\s+', '', line), 'appendix'
            elif (article := ARTICLE.match(line)) and chunk_type not in {'supplement', 'appendix'}:
                flush()
                key = f'제{int(article[1])}조' + (f'의{int(article[2])}' if article[2] else '')
                chunk_type = 'article'
        elif QA_QUESTION.match(line):
            flush()
            key, chunk_type = re.sub(r'\s+', '', line), 'qa'
        elif chunk_type != 'qa' and TOPIC.match(line) and not re.search(r'[·…]{2,}', line):
            flush()
            key, chunk_type = re.sub(r'\s+', '', line), 'topic'
        buffer.append(block)
    flush()
    return chunks


def digest(data):
    return sha256(data).hexdigest()


def compare(previous, current):
    if previous['document']['doc_id'] != current['document']['doc_id']:
        raise ValueError('Previous manifest belongs to a different document')
    old = {c['logical_key']: c['content_hash'] for c in previous['chunks']}
    new = {c['logical_key']: c['content_hash'] for c in current['chunks']}
    result = dict(added=[], modified=[], removed=[], unchanged=[])
    for key in sorted(old.keys() | new.keys()):
        state = ('added' if key not in old else 'removed' if key not in new else
                 'unchanged' if old[key] == new[key] else 'modified')
        result[state].append(key)
    return result


def ingest(path, *, doc_id, kind, title=None, revision_date=None, effective_date=None,
           owner_dept=None, previous=None):
    path = Path(path)
    if kind not in {'regulation', 'manual'} or not re.fullmatch(r'[A-Za-z0-9_-]+', doc_id):
        raise ValueError('Invalid document kind or ID')
    suffix = path.suffix.lower()
    if suffix not in {'.hwpx', '.pdf'}:
        raise ValueError('Supported formats: HWPX and PDF')
    with path.open('rb') as file:
        source_bytes = file.read(MAX_UPLOAD + 1)
    if len(source_bytes) > MAX_UPLOAD:
        raise ValueError('Upload size limit exceeded')
    source_hash = digest(source_bytes)
    warnings = []
    filename = re.fullmatch(
        r'(.+?)\s*\((\d{4})년(?:도)?\s*(\d{1,2})월\s*(\d{1,2})일\s*(?:제명)?개정\)',
        path.stem)
    if revision_date is None and filename:
        revision_date = date(*map(int, filename.groups()[1:])).isoformat()
        warnings.append('Revision date inferred from filename')
    revision_date = date.fromisoformat(revision_date).isoformat() if revision_date else None
    effective_date = date.fromisoformat(effective_date).isoformat() if effective_date else None
    version_id = f'{revision_date or "undated"}-{source_hash}'
    # Parse the exact bytes used to derive the version ID.
    with NamedTemporaryFile(suffix=suffix) as snapshot:
        snapshot.write(source_bytes)
        snapshot.flush()
        blocks = hwpx_blocks(snapshot.name) if suffix == '.hwpx' else pdf_blocks(snapshot.name, warnings)
        chunks = chunk_blocks(blocks, kind, doc_id, version_id)
    if not chunks:
        raise ValueError('No extractable content')
    if kind == 'regulation' and not any(c['type'] == 'article' for c in chunks):
        warnings.append('No article headings found')
    manifest = {'parser_version': '1.0.0', 'document': {
        'doc_id': doc_id, 'version_id': version_id,
        'title': title or (filename[1].strip() if filename else path.stem),
        'kind': kind, 'revision_date': revision_date, 'effective_date': effective_date,
        'owner_dept': owner_dept, 'status': 'pending_review', 'source_file': path.name,
        'source_format': suffix[1:], 'source_sha256': source_hash},
        'warnings': warnings, 'chunks': chunks}
    if previous is not None:
        manifest['changes'] = compare(previous, manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--doc-id', required=True)
    parser.add_argument('--kind', choices=['regulation', 'manual'], required=True)
    parser.add_argument('--title')
    parser.add_argument('--revision-date')
    parser.add_argument('--effective-date')
    parser.add_argument('--owner-dept')
    parser.add_argument('--previous', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = vars(parser.parse_args())
    source, output, previous = (args.pop(key) for key in ('input', 'output', 'previous'))
    if output.resolve() in {p.resolve() for p in (source, previous) if p is not None}:
        parser.error('Output must differ from input and previous manifest')
    manifest = ingest(source, previous=json.loads(previous.read_text(encoding='utf-8')) if previous else None, **args)
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=output.parent, delete=False) as temporary:
        temp_path = Path(temporary.name)
        try:
            json.dump(manifest, temporary, ensure_ascii=False, indent=2)
            temporary.write('\n')
            temporary.close()
            os.replace(temp_path, output)
        finally:
            temp_path.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
