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


def test_multiline_heading_and_inserted_table_row(root, monkeypatch):
    monkeypatch.setenv("P10_CHAT_DIR", str(root))
    path = root / "docs/01.docx"
    doc = Document(path)
    doc.paragraphs[0].add_run("\nПорядок")
    doc.save(path)
    para = doc.paragraphs[0].text
    doc_edit.apply(root, [edit(1, para, "replace", "\nПорядок", "\nРегламент")])
    result = mcp_doc.call("insert_table_row", {"document_id":1, "version":1, "table":1, "row":1,
                          "position":"before", "expected_cells":["Статус: ожидается"],
                          "values":["Новая строка"], "items":["таблица"]})
    assert result["version"] == 2
    changed = Document(doc_edit.current(root,1)[1])
    assert changed.paragraphs[0].text.endswith("\nРегламент")
    assert [row.cells[0].text for row in changed.tables[0].rows] == ["Новая строка","Статус: ожидается"]


def test_section_replaces_range_and_preserves_links(root, monkeypatch):
    import pymupdf as pdf
    monkeypatch.setenv("P10_CHAT_DIR", str(root))
    (root/"chat.json").write_text(json.dumps({"documents":[{"n":1,"name":"Акт.docx"},{"n":2,"name":"Проект.pdf"}]}))
    base=Document()
    base.add_paragraph("Keep")
    link=OxmlElement("w:hyperlink")
    from docx.oxml.ns import qn
    link.set(qn("w:anchor"),"Section")
    base.paragraphs[0]._p.append(link)
    old=base.add_paragraph("Old section",style="Heading 1")
    mark=OxmlElement("w:bookmarkStart");mark.set(qn("w:id"),"17");mark.set(qn("w:name"),"Section");old._p.append(mark)
    mark=OxmlElement("w:bookmarkEnd");mark.set(qn("w:id"),"17");old._p.append(mark)
    base.add_paragraph("Suffix")
    base.save(root/"docs/01.docx")
    with pdf.open() as project:
        page=project.new_page()
        for y,label in zip((50,150,250),["Draft heading","New section","Other proposal"]):
            page.insert_text((50,y),label)
        project.save(root/"docs/02.pdf")
    def point(y):
        return {"page":1,"y":y}
    args={"document_id":1,"version":0,"source_id":2,
          "first_block":2,"last_block":2,"templates":dict.fromkeys(("body","title","heading","caption","table"),2),
          "source_start":point(100),"source_end":point(200)}
    with pytest.raises(ValueError,match="пересекает текст"):
        mcp_doc.call("prepare_section",dict(args,source_start=point(148)))
    assert doc_edit.current(root,1)[2]==0
    plan=mcp_doc.call("prepare_section",args)["plan_id"]
    assert doc_edit.current(root,1)[2]==0
    content=mcp_doc.call("inspect_section",dict(plan_id=plan,view="content",start=1,count=40))
    assert content["entries"][0]["text"]=="New section"
    mcp_doc.call("update_section",dict(plan_id=plan,paragraphs=[dict(block_id=2,expected_text="New section",text="New section",template_block=2)],links=[],anchors=[dict(name="Section",block_id=2)]))
    mcp_doc.call("replace_section",dict(document_id=1,version=0,plan_id=plan,items=["раздел"]))
    result=Document(doc_edit.current(root,1)[1])
    assert [p.text for p in result.paragraphs]==["Keep","New section","Suffix"]
    assert result.paragraphs[1].style.name=="Heading 1"
    assert result.paragraphs[0].hyperlinks[0].fragment=="Section"
    assert result.paragraphs[1]._p.xpath("./w:bookmarkStart")[0].get(qn("w:name"))=="Section"


def test_section_link_decisions_are_explicit_and_versioned(root, monkeypatch):
    import pymupdf as pdf
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml.ns import qn
    monkeypatch.setenv("P10_CHAT_DIR", str(root))
    info={"documents":[{"n":1,"name":"Акт.docx"},{"n":2,"name":"Проект.pdf"}]}
    (root/"chat.json").write_text(json.dumps(info))
    base=Document()
    base.add_paragraph("Keep")
    p=base.add_paragraph("Old source")
    for address in ("https://example.test/a","https://example.test/b"):
        h=OxmlElement("w:hyperlink")
        h.set(qn("r:id"),base.part.relate_to(address,RT.HYPERLINK,is_external=True))
        run=OxmlElement("w:r")
        text=OxmlElement("w:t")
        text.text=" reference"
        props=OxmlElement("w:rPr")
        color=OxmlElement("w:color")
        color.set(qn("w:val"),"0066CC")
        props.append(color)
        run.append(props)
        run.append(text)
        h.append(run)
        p._p.append(h)
    base.add_paragraph("Suffix")
    base.save(root/"docs/01.docx")
    with pdf.open() as p:
        p.new_page().insert_text((50,150),"New reference source")
        p.save(root/"docs/02.pdf")
    args=dict(document_id=1,version=0,source_id=2,first_block=2,last_block=2,
              templates=dict.fromkeys(("body","title","heading","caption","table"),2),
              source_start=dict(page=1,y=100),source_end=dict(page=1,y=200))
    plan=mcp_doc.call("prepare_section",args)["plan_id"]
    links=mcp_doc.call("inspect_section",dict(plan_id=plan,view="links",start=1,count=40))["entries"]
    assert len(links)==2 and links[0]["address"]!=links[1]["address"]
    commit=dict(document_id=1,version=0,plan_id=plan,items=["section"])
    with pytest.raises(ValueError,match="решения по ссылкам"):
        mcp_doc.call("replace_section",commit)
    assert doc_edit.current(root,1)[2]==0
    mcp_doc.call("update_section",dict(plan_id=plan,paragraphs=[],anchors=[],links=[
        dict(id="L1",action="keep",reason="same act",targets=[dict(block_id=2,text="reference",occurrence=1)]),
        dict(id="L2",action="review",reason="new source ambiguous",targets=[])]))
    receipt=mcp_doc.call("replace_section",commit)
    assert receipt["verified_original_link_occurrences"]==2
    p=Document(doc_edit.current(root,1)[1]).paragraphs[1]
    assert p.text=="New reference source" and p.hyperlinks[0].address=="https://example.test/a"
    assert str(p.hyperlinks[0].runs[0]._r.rPr.color.val) == "0066CC"
    assert len(receipt["links_for_review"])==1
    args=dict(document_id=1,version=1,items=["resolved link"],changes=[
        dict(block_id=2,expected_text="New reference source",text="source",occurrence=1,
             action="set",address="https://example.test/b",anchor="",source_review=plan+":L2")])
    mcp_doc.call("set_links",args)
    result=Document(doc_edit.current(root,1)[1])
    assert result.paragraphs[1].text=="New reference source"
    assert [h.address for h in result.paragraphs[1].hyperlinks]==["https://example.test/a","https://example.test/b"]
    assert mcp_doc.call("export_document",dict(document_id=1,version=2,format="docx",
                         draft=False,include_original=False)).get("links_for_review",0)==0

    assert Document(root/"docs/01.docx").paragraphs[1].text=="Old source reference reference"
    with pytest.raises(ValueError,match="версия изменилась"):
        mcp_doc.call("update_section",dict(plan_id=plan,paragraphs=[],anchors=[],links=[]))
