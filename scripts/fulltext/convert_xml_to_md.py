"""将 PMC/JATS 文章和 BITS 书籍章节 XML 转换为 Markdown。

保留元数据、正文、参考文献与可解析表格；未知结构保留为 XML 块。
支持独立命令行使用，也供批量全文转换脚本调用；可选附加原始 XML。"""

from __future__ import annotations

import argparse
import os
from copy import deepcopy
import re
from pathlib import Path
from urllib.parse import quote

from lxml import etree

#: Inline tags worth preserving verbatim; everything else is flattened.
_INLINE_KEEP = {"sup", "sub"}


def local_name(element: etree._Element) -> str:
    # JATS files may carry processing instructions/comments, which lxml yields
    # during iteration but which do not have an XML tag name.
    return etree.QName(element).localname if isinstance(element.tag, str) else ""


def join_fragments(parts: list[str]) -> str:
    """Join text fragments, inserting a space only where two words would merge.

    JATS relies on element boundaries for word breaks, and the boundaries carry
    no whitespace of their own: ``<surname>Holmes</surname><given-names>EA
    </given-names>`` is two words, ``(<year>2007</year>)`` is one parenthetical.
    Joining unconditionally renders ``( 2007 )``; joining never renders
    ``HolmesEA``.  A space goes in only when the characters either side of a
    boundary are both alphanumeric -- every other pair already reads correctly
    concatenated, and any whitespace the source did supply collapses below.
    """
    out = ""
    for part in parts:
        if not part:
            continue
        if out and out[-1].isalnum() and part[0].isalnum():
            out += " "
        out += part
    return re.sub(r"\s+", " ", out).strip()


def _render_inline(element: etree._Element | None, keep_markers: bool) -> str:
    if element is None:
        return ""
    parts: list[str] = [element.text or ""]
    for node in element:
        name = local_name(node)
        if keep_markers and name in {"inline-formula", "disp-formula", "math"}:
            parts.append(etree.tostring(node, encoding="unicode", with_tail=False))
            parts.append(node.tail or "")
            continue
        inner = _render_inline(node, keep_markers)
        if keep_markers and name in _INLINE_KEEP and inner:
            parts.append(f"<{name}>{inner}</{name}>")
        else:
            parts.append(inner)
        parts.append(node.tail or "")
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def text_of(element: etree._Element | None) -> str:
    """Plain text, with no inline markup."""
    return _render_inline(element, keep_markers=False)


def inline_text(element: etree._Element | None) -> str:
    """Text with ``sup``/``sub`` kept as inline tags.

    A citation superscript flattened into the preceding word is not the same
    string: ``TSK-11`` + ``21`` reads as ``TSK-1121``.  Keeping the tag leaves
    the boundary visible for the two tags where it changes the meaning.
    """
    return _render_inline(element, keep_markers=True)


def child(element: etree._Element, name: str) -> etree._Element | None:
    return next((node for node in element if local_name(node) == name), None)


def children(element: etree._Element, name: str) -> list[etree._Element]:
    return [node for node in element if local_name(node) == name]


def heading(level: int, title: str) -> list[str]:
    return ["#" * min(max(level, 1), 6) + " " + title, ""]


def render_table(table_wrap: etree._Element, asset_dir: Path | None = None) -> list[str]:
    """Render a JATS ``table-wrap`` as a GitHub-flavoured Markdown table."""
    caption = inline_text(child(table_wrap, "caption"))
    label = text_of(child(table_wrap, "label"))
    lines = [f"**{' '.join(part for part in (label, caption) if part)}**".strip(), ""]

    table = next((node for node in table_wrap.iter() if local_name(node) == "table"), None)
    if table is None:
        if asset_dir is not None and re.fullmatch(r"[A-Za-z0-9_.-]+", table_wrap.get("id") or ""):
            project = Path(__file__).resolve().parents[2]
            pmcid = asset_dir.name
            sidecar = project / "data/processed/table_ocr" / pmcid / (table_wrap.get("id") + ".md")
            if sidecar.is_file():
                output_dir = asset_dir.parent.parent
                image_root = os.path.relpath(project / "data/fulltext/table_images" / pmcid, output_dir)
                ocr_root = os.path.relpath(sidecar.parent, output_dir)
                recovered = sidecar.read_text(encoding="utf-8").replace("{IMAGE_ROOT}", image_root).replace("{OCR_ROOT}", ocr_root)
                return lines + [recovered.strip(), ""]
        graphics = [node for node in table_wrap.iter() if local_name(node) in {"graphic", "inline-graphic"}]
        if graphics:
            lines += ["*Table content is an image in the source XML and cannot be extracted as text.*", ""]
            for graphic in graphics:
                href = graphic.get("{http://www.w3.org/1999/xlink}href", "")
                if href:
                    lines += [f"Image reference in source XML (file not included): `{href}`", ""]
            if note := text_of(child(table_wrap, "table-wrap-foot")):
                lines += [f"*Table note: {note}*", ""]
            return lines
        return lines + ["*Table content is not available as structured text in the source XML.*", ""]
    rows = [node for node in table.iter() if local_name(node) == "tr"]
    grid: list[dict[int, str]] = []
    pending: dict[int, tuple[int, str]] = {}
    for row in rows:
        occupied = {col: value for col, (_, value) in pending.items()}
        next_pending = {col: (remaining - 1, value) for col, (remaining, value) in pending.items() if remaining > 1}
        col = 0
        for cell in row:
            if local_name(cell) not in {"th", "td"}:
                continue
            try:
                rowspan = max(1, int(cell.get("rowspan", "1")))
                colspan = max(1, int(cell.get("colspan", "1")))
            except ValueError as exc:
                raise ValueError("Invalid table rowspan or colspan") from exc
            if rowspan > 1000 or colspan > 1000:
                raise ValueError("Unreasonably large table rowspan or colspan")
            while any((col + offset) in occupied for offset in range(colspan)):
                col += 1
            value = inline_text(cell).replace("|", r"\|")
            for offset in range(colspan):
                position = col + offset
                occupied[position] = value
                if rowspan > 1:
                    next_pending[position] = (rowspan - 1, value)
            col += colspan
        if occupied:
            grid.append(occupied)
        pending = next_pending
    if not grid:
        return lines
    width = max(max(row) for row in grid) + 1
    parsed = [[row.get(col, "") for col in range(width)] for row in grid]
    lines.append("| " + " | ".join(parsed[0]) + " |")
    lines.append("| " + " | ".join(["---"] * width) + " |")
    lines.extend("| " + " | ".join(row) + " |" for row in parsed[1:])

    if note := text_of(child(table_wrap, "table-wrap-foot")):
        lines += ["", f"*Table note: {note}*"]
    return lines


def render_element(node: etree._Element, level: int, asset_dir: Path | None = None) -> list[str]:
    """Render one block-level JATS element, recursing into ``sec``."""
    name = local_name(node)

    if name == "title":
        # ``title`` is consumed by the ``sec`` branch, which knows the depth.
        return []
    if name == "sec":
        title = text_of(child(node, "title"))
        lines = heading(level, title) if title else []
        for inner in node:
            if local_name(inner) != "title":
                lines.extend(render_element(inner, level + 1, asset_dir))
        return lines
    if name == "p":
        block_names = {"fig", "table-wrap", "disp-formula", "disp-formula-group", "list", "boxed-text"}
        if any(local_name(inner) in block_names for inner in node):
            lines = []
            paragraph = etree.Element("p")
            paragraph.text = node.text
            for inner in node:
                if local_name(inner) in block_names:
                    value = inline_text(paragraph)
                    if value:
                        lines.extend([value, ""])
                    lines.extend(render_element(inner, level, asset_dir))
                    paragraph = etree.Element("p")
                    paragraph.text = inner.tail
                else:
                    paragraph.append(deepcopy(inner))
            value = inline_text(paragraph)
            if value:
                lines.extend([value, ""])
            return lines
        value = inline_text(node)
        return [value, ""] if value else []
    if name == "table-wrap":
        return render_table(node, asset_dir) + [""]
    if name == "fig":
        caption = " ".join(
            part for part in (text_of(child(node, "label")), inline_text(child(node, "caption"))) if part
        )
        lines = [f"*{caption}*", ""] if caption else []
        graphics = [g for g in node.iter() if local_name(g) in {"graphic", "inline-graphic"} and g.get("content-type") != "thumb"]
        for graphic in graphics:
            href = graphic.get("{http://www.w3.org/1999/xlink}href", "")
            cloud = next((pi.text for pi in graphic if isinstance(pi, etree._ProcessingInstruction) and pi.target == "cloudpmc-path"), None)
            if href and asset_dir is not None and Path(href).name == href and (asset_dir / href).is_file():
                relative = f"assets/{asset_dir.name}/{href}"
                lines += [f"![{text_of(child(node, 'label')) or 'Figure'}]({quote(relative, safe='/')})", ""]
            elif cloud and cloud.startswith("blobs/") and ".." not in cloud.split("/"):
                lines += [f"![{text_of(child(node, 'label')) or 'Figure'}](https://cdn.ncbi.nlm.nih.gov/pmc/{quote(cloud, safe='/')})", ""]
            elif href:
                lines += [f"Image reference in source XML (file not included): `{href}`", ""]
        return lines
    if name in {"disp-formula", "disp-formula-group", "inline-formula"}:
        return ["```xml", etree.tostring(node, encoding="unicode", with_tail=False), "```", ""]
    if name in {"list", "boxed-text"}:
        lines: list[str] = []
        for item in node.iter():
            if local_name(item) == "list-item" and (value := inline_text(item)):
                lines.append(f"- {value}")
        return lines + [""] if lines else []
    if name == "disp-quote" or name == "statement":
        value = inline_text(node)
        return [f"> {value}", ""] if value else []
    if name == "supplementary-material":
        value = text_of(child(node, "caption")) or inline_text(node)
        return [f"*Supplementary material: {value}*", ""] if value else []
    if name == "def-list":
        lines = []
        for item in node:
            term = text_of(child(item, "term"))
            definition = " ".join(inline_text(d) for d in children(item, "def"))
            if term or definition:
                lines.append(f"- **{term}**: {definition}".strip())
        return lines + [""] if lines else []
    # Unknown JATS elements must not silently disappear.
    return ["```xml", etree.tostring(node, encoding="unicode", with_tail=False), "```", ""] if name else []


def render_blocks(container: etree._Element, level: int, asset_dir: Path | None = None) -> list[str]:
    lines: list[str] = []
    for node in container:
        lines.extend(render_element(node, level, asset_dir))
    return lines


def render_authors(article_meta: etree._Element) -> str:
    authors: list[str] = []
    for contrib in article_meta.iter():
        if local_name(contrib) != "contrib" or contrib.get("contrib-type") != "author":
            continue
        name = child(contrib, "name")
        if name is None:
            continue
        surname = text_of(child(name, "surname"))
        given = text_of(child(name, "given-names"))
        if surname or given:
            authors.append(" ".join(part for part in (given, surname) if part))
    return "; ".join(authors)


def render_metadata(article_meta: etree._Element, journal: str, pmcid: str) -> str:
    pub_date = next((node for node in article_meta.iter() if local_name(node) == "pub-date"), None)
    year = text_of(child(pub_date, "year")) if pub_date is not None else ""
    doi = next(
        (
            text_of(node)
            for node in article_meta.iter()
            if local_name(node) == "article-id" and node.get("pub-id-type") == "doi"
        ),
        "",
    )
    parts = [part for part in (journal, year) if part]
    return " · ".join(
        [*parts, f"DOI: {doi}" if doi else "", f"PMC: {pmcid}" if pmcid else ""]
    ).strip(" ·")


def render_references(ref_list: etree._Element) -> list[str]:
    lines = heading(2, "References")
    for reference in ref_list:
        if local_name(reference) != "ref":
            continue
        label = text_of(child(reference, "label"))
        value = re.sub(
            r"\s+", " ", " ".join(inline_text(node) for node in reference if local_name(node) != "label")
        ).strip()
        if value:
            lines.append(f"{label} {value}".strip())
    lines.append("")
    return lines


def convert(xml_path: Path, output_path: Path, include_xml: bool = False) -> Path:
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    root = etree.parse(str(xml_path), parser).getroot()
    asset_dir = output_path.parent / "assets" / xml_path.stem
    pmcid = ""

    # PMC delivers some articles as a standalone ``<article>`` and others in
    # an official ``<pmc-articleset>`` wrapper.  Rendering against the wrapper
    # itself silently loses front/body/back, producing a title-only Markdown
    # file, so unwrap the single article before traversing JATS content.
    if local_name(root) == "pmc-articleset":
        article = next((node for node in root if local_name(node) == "article"), None)
        if article is None:
            raise ValueError(f"No <article> found in PMC article set: {xml_path}")
        root = article

    book_meta = None
    if local_name(root) == "book-part-wrapper":
        book = next((node for node in root if local_name(node) == "book-part"), None)
        if book is None:
            raise ValueError(f"No <book-part> in {xml_path}")
        root = book
        book_meta = child(root, "book-part-meta")

    front = next((node for node in root if local_name(node) == "front"), None)
    article_meta = next((node for node in front.iter() if local_name(node) == "article-meta"), None) if front is not None else None
    if article_meta is None and book_meta is not None:
        article_meta = book_meta
    if article_meta is not None:
        pmcid = next((text_of(node) for node in article_meta.iter()
                      if local_name(node) == "article-id" and node.get("pub-id-type") == "pmcid"), "")

    title = text_of(next((node for node in article_meta.iter() if local_name(node) == "article-title"), None)) if article_meta is not None else ""
    if not title and book_meta is not None:
        title_group = child(book_meta, "title-group")
        title = text_of(child(title_group, "title")) if title_group is not None else ""
    journal = text_of(next((node for node in front.iter() if local_name(node) == "journal-title"), None)) if front is not None else ""

    lines: list[str] = [*heading(1, title or pmcid or xml_path.stem)]
    if article_meta is not None:
        if authors := render_authors(article_meta):
            lines += [authors, ""]
        if metadata := render_metadata(article_meta, journal, pmcid):
            lines += [metadata, ""]

        abstract = child(article_meta, "abstract")
        if abstract is not None:
            lines += heading(2, "Abstract")
            lines += render_blocks(abstract, 3, asset_dir)
        for kwd_group in children(article_meta, "kwd-group"):
            keywords = [text_of(kwd) for kwd in children(kwd_group, "kwd")]
            if any(keywords):
                lines += [f"**Keywords:** {'; '.join(k for k in keywords if k)}", ""]

    body = next((node for node in root if local_name(node) == "body"), None)
    if body is None or not text_of(body):
        raise ValueError(f"No article body in {xml_path}")
    lines += render_blocks(body, 2, asset_dir)

    back = next((node for node in root if local_name(node) == "back"), None)
    if back is not None:
        for node in back:
            name = local_name(node)
            if name == "ref-list":
                lines += render_references(node)
            elif name == "ack":
                lines += heading(2, "Acknowledgements")
                lines += render_blocks(node, 3, asset_dir)
            else:
                lines += render_element(node, 2, asset_dir)

    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() + "\n"
    if include_xml:
        source = xml_path.read_text(encoding="utf-8")
        fence = "`" * max(3, max((len(x) for x in re.findall(r"`+", source)), default=0) + 1)
        text += "\n<details>\n<summary>Original XML</summary>\n\n" + fence + "xml\n" + source.rstrip() + "\n" + fence + "\n\n</details>\n"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(text, encoding="utf-8")
    return output_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xml", nargs="+", type=Path, help="One or more PMC/JATS XML files")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("data/extraction/md"),
        help="Where <PMCID>_fulltext.md is written when --output is not given",
    )
    parser.add_argument("--output", type=Path, help="Explicit output path; only valid for a single input")
    parser.add_argument("--include-xml", action="store_true", help="Append the original XML")
    args = parser.parse_args()

    if args.output is not None and len(args.xml) > 1:
        parser.error("--output takes a single input; use --output-dir for several")

    for xml_path in args.xml:
        output = args.output or args.output_dir / f"{xml_path.stem}_fulltext.md"
        path = convert(xml_path, output, include_xml=args.include_xml)
        print(f"{path} ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
