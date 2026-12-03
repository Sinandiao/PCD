#!/usr/bin/env python3
"""补充下载 Europe PMC 开放获取书籍章节的 XML。

查询数据库中符合条件且尚无全文的纳入文献，保存到
data/fulltext/europe_pmc_books，并将下载来源和路径写回数据库。"""
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from pathlib import Path
import sqlite3
import xml.etree.ElementTree as ET
import requests

ROOT=Path(__file__).resolve().parents[2]
URL='https://www.ebi.ac.uk/europepmc/webservices/soap'
out=ROOT/'data/fulltext/europe_pmc_books';out.mkdir(parents=True,exist_ok=True)
with sqlite3.connect(ROOT/'data/raw/pcd.sqlite') as db:
    rows=db.execute("SELECT pmid FROM included_articles WHERE fulltext_path IS NULL AND oa_status='open' AND pmcid IS NULL ORDER BY pmid").fetchall()
    for (pmid,) in rows:
        if not pmid.isdigit(): raise ValueError('Invalid PMID')
        body=f'<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" xmlns:web="http://webservice.cdb.ebi.ac.uk/"><soap:Body><web:getBookXML><id>{pmid}</id><source>MED</source></web:getBookXML></soap:Body></soap:Envelope>'
        try:
            r=requests.post(URL,data=body,headers={'Content-Type':'text/xml; charset=utf-8','SOAPAction':''},timeout=60);r.raise_for_status()
            message=BytesParser(policy=policy.default).parsebytes(('Content-Type: '+r.headers.get('Content-Type','')+'\r\nMIME-Version: 1.0\r\n\r\n').encode()+r.content)
            parts=list(message.iter_parts()) if message.is_multipart() else [message]
            soap=ET.fromstring(parts[0].get_payload(decode=True))
            if soap.findtext('.//pmid')!=pmid or (soap.findtext('.//isOpenAccess') or '').lower()!='y':
                print(pmid,'not open or not found',flush=True); continue
            attachment=next((x for x in parts[1:] if x.get_content_type() in ('application/xml','text/xml')),None)
            if attachment is None: print(pmid,'no attachment',flush=True);continue
            content=attachment.get_payload(decode=True);root=ET.fromstring(content)
            if root.tag.rsplit('}',1)[-1]!='book-part-wrapper' or not list(root.iter('body')): raise ValueError('Invalid full-text book XML')
            path=out/(pmid+'.xml');temp=path.with_suffix('.tmp');temp.write_bytes(content);temp.replace(path)
            with db: db.execute("UPDATE articles SET fulltext_path=?,fulltext_status='downloaded',fulltext_source=?,fulltext_license=NULL,fulltext_checked_at=?,fulltext_error=NULL WHERE pmid=? AND fulltext_path IS NULL",(path.relative_to(ROOT).as_posix(),URL,datetime.now(timezone.utc).isoformat(),pmid))
            print(pmid,'saved',flush=True)
        except (requests.RequestException,ValueError,ET.ParseError,OSError) as exc: print(pmid,'error',type(exc).__name__,flush=True)
