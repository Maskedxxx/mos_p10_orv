import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from docx import Document
from docx.oxml import OxmlElement
from app import doc_edit, mcp_doc


def edit(block_id, expected_text, action, old_text='', new_text='', version=0):
    return SimpleNamespace(document_id=1, version=version, block_id=block_id, expected_text=expected_text,
                           action=action, old_text=old_text, new_text=new_text)


@pytest.fixture
def root(tmp_path):
    (tmp_path / 'docs').mkdir()
    (tmp_path / 'chat.json').write_text(json.dumps({'documents':[{'n':1, 'name':'Акт.docx'}]}))
    doc = Document()
    p = doc.add_paragraph(style='Normal')
    p.add_run('Срок ').bold = True
    p.add_run('30 ')
    p.add_run('дней').italic = True
    doc.add_paragraph('Сохранить без изменений')
    table = doc.add_table(rows=1, cols=1)
    table.cell(0,0).text = 'Статус: ожидается'
    doc.save(str(tmp_path / 'docs' / '01.docx'))
    return tmp_path


def test_two_versions_keep_original_runs_and_table(root):
    path, version, name, changes = doc_edit.apply(root, [edit(1,'Срок 30 дней','replace','30 дней','15 дней')])
    assert version == 1 and changes == [{'before':'30 дней','after':'15 дней'}]
    d = Document(str(path))
    assert d.paragraphs[0].text == 'Срок 15 дней' and d.paragraphs[0].runs[0].bold
    assert d.paragraphs[1].text == 'Сохранить без изменений'
    assert d.tables[0].cell(0,0).text == 'Статус: ожидается'
    assert Document(str(root / 'docs/01.docx')).paragraphs[0].text == 'Срок 30 дней'
    path2, version2, _, _ = doc_edit.apply(root, [edit(3,'Статус: ожидается','replace','ожидается','готово',version=1)])
    d2 = Document(str(path2))
    assert version2 == 2 and d2.paragraphs[0].text == 'Срок 15 дней'
    assert d2.tables[0].cell(0,0).text == 'Статус: готово'


def test_insert_and_delete_across_runs(root):
    target, _, _, _ = doc_edit.apply(root, [edit(1,'Срок 30 дней','delete','30 '),
                                            edit(2,'Сохранить без изменений','insert_after',new_text='Новый пункт')])
    d=Document(str(target))
    assert [p.text for p in d.paragraphs] == ['Срок дней','Сохранить без изменений','Новый пункт']
    assert d.paragraphs[0].runs[0].bold and d.paragraphs[0].runs[-1].italic


def test_ambiguous_fragment_and_stale_version_make_no_file(root):
    with pytest.raises(ValueError):
        doc_edit.apply(root, [edit(1,'Срок 30 дней','replace','не найден','другое')])
    assert doc_edit.current(root,1)[2] == 0
    doc = Document(str(root / 'docs/01.docx'))
    doc.paragraphs[0].add_run(' 30 дней')
    doc.save(str(root / 'docs/01.docx'))
    with pytest.raises(ValueError, match='повторяется'):
        doc_edit.apply(root, [edit(1,'Срок 30 дней 30 дней','replace','30 дней','15 дней')])
    with pytest.raises(ValueError, match='Версия'):
        doc_edit.apply(root, [edit(1,'Срок 30 дней 30 дней','replace','Срок','Период',version=1)])
    assert doc_edit.current(root,1)[2] == 0


def test_atomic_multiple_edits_and_unsupported_complex_run(root):
    with pytest.raises(ValueError):
        doc_edit.apply(root, [edit(1,'Срок 30 дней','replace','30','15'), edit(2,'неверный текст','delete','нет')])
    assert doc_edit.current(root,1)[2] == 0
    doc = Document(str(root / 'docs/01.docx'))
    doc.paragraphs[0].runs[1]._r.append(OxmlElement('w:fldChar'))
    doc.save(str(root / 'docs/01.docx'))
    with pytest.raises(ValueError, match='сложное оформление'):
        doc_edit.apply(root, [edit(1,'Срок 30 дней','replace','30','15')])
    assert doc_edit.current(root,1)[2] == 0


def test_mcp_search_and_isolation(root, monkeypatch):
    monkeypatch.setenv('P10_CHAT_DIR', str(root))
    docs = mcp_doc.call('list_documents', {})
    assert docs == [{'document_id':1,'name':'Акт.docx','version':0}]
    got = mcp_doc.call('read_document', {'document_id':1,'query':'ожидается'})
    assert got['blocks'] == [{'block_id':3,'text':'Статус: ожидается'}]
    with pytest.raises(ValueError):
        mcp_doc.call('read_document', {'document_id':999})
