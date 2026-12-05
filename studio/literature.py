from __future__ import annotations

import hashlib
import html
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path

from .common import slug, write


def cited_papers(folder,question):
    records=[]
    identifiers=dict.fromkeys(re.findall(r"(?:arXiv\s*:\s*|https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/)(\d{4}\.\d{4,5}(?:v\d+)?)",question,re.I))
    for ident in identifiers:
        url="https://arxiv.org/pdf/"+ident
        existing=next((folder/"02_文献").glob("*-arXiv-"+ident+".pdf"),None)
        try:
            if existing is None:
                req=urllib.request.Request(url,headers={"User-Agent":"PSF-local-research/1.0"})
                with urllib.request.urlopen(req,timeout=18) as resp: raw=resp.read(32*1024**2+1)
                if not raw.startswith(b"%PDF"): raise ValueError("来源未返回 PDF。")
                name=attach(folder,"arXiv-"+ident+".pdf",raw)
            else: name=existing.name
            records.append({"type":"arXiv 原文","source":url,"file":name,"excerpt":"保留可查页码的 PDF。"})
        except (OSError,ValueError,RuntimeError) as exc: records.append({"type":"检索中断","source":url,"excerpt":str(exc)})
    dois=dict.fromkeys(x.rstrip(".,。)") for x in re.findall(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+",question,re.I))
    for doi in dois:
        url="https://api.crossref.org/works/"+urllib.parse.quote(doi,safe="")
        try:
            with urllib.request.urlopen(url,timeout=12) as resp: item=json.load(resp)["message"]
            records.append({"type":"指定 DOI 题录","source":"https://doi.org/"+item["DOI"],
                            "title":(item.get("title") or [""])[0],
                            "excerpt":html.unescape(re.sub(r"<[^>]+>"," ",item.get("abstract","")))[:2400]})
        except (OSError,KeyError,ValueError) as exc: records.append({"type":"检索中断","source":url,"excerpt":str(exc)})
    return records


def attach(folder, name, data):
    base=slug(Path(name).name)
    ext=Path(base).suffix.lower()
    if ext not in (".pdf",".md",".txt",".lean"): raise ValueError("参考资料支持 PDF、Markdown、文本和 Lean 源码。")
    if len(data)>32*1024*1024: raise ValueError("单份资料请小于 32 MB。")
    key=hashlib.sha256(data).hexdigest()[:12]
    dest=folder/"02_文献"/(key+"-"+base)
    if ext==".pdf":
        import pymupdf
        with pymupdf.open(stream=data,filetype="pdf") as reader:
            if reader.needs_pass: raise ValueError("请提供可读取的 PDF。")
            text="\n\n".join(f"[PDF 第{i}页]\n"+(p.get_text(sort=True).strip() or "本页仅有图像，未提取到文字。") for i,p in enumerate(reader,1))
    else:
        text=data.decode("utf-8-sig",errors="replace")
    if not dest.exists(): dest.write_bytes(data)
    write(dest.with_suffix(dest.suffix+".摘录.txt"),text)
    return dest.name


def references(folder, query):
    sources=[]
    for p in sorted((folder/"02_文献").glob("*.摘录.txt")):
        text=p.read_text(encoding="utf-8")
        # For long documents show the opening and passages matching terms from the question.
        chunks=re.split(r"(?=\[PDF 第\d+页\])",text) if "[PDF 第" in text else [text[i:i+2500] for i in range(0,len(text),2500)]
        words=set(re.findall(r"[A-Za-z]{3,}|[\u4e00-\u9fff]{2,4}",query.lower()))
        if not chunks: chunks=["该文件没有可提取的文字。"]
        ranked=sorted(range(len(chunks)),key=lambda i:-sum(chunks[i].lower().count(k) for k in words))
        excerpt="\n".join(chunks[i][:2800] for i in dict.fromkeys([0,*ranked[:3]]))[:8000]
        sources.append({"source":p.name.removesuffix(".摘录.txt"),"type":"用户资料","excerpt":excerpt})
    return sources


def find_papers(terms):
    url="https://api.crossref.org/works?"+urllib.parse.urlencode(
        {"query.bibliographic":terms[:350],"rows":4,"select":"DOI,title,author,published,URL,abstract"})
    try:
        req=urllib.request.Request(url,headers={"User-Agent":"PSF-local-literature/1.0 (research metadata)"})
        with urllib.request.urlopen(req,timeout=12) as resp:
            items=json.load(resp)["message"]["items"]
        return [{"source":"https://doi.org/"+x["DOI"],"title":(x.get("title") or [""])[0],
                 "year":x.get("published",{}).get("date-parts",[[]])[0],
                 "type":"Crossref 题录","excerpt":html.unescape(re.sub(r"<[^>]+>"," ",x.get("abstract","")))[:1700]}
                for x in items if x.get("DOI")]
    except (OSError,ValueError,KeyError) as exc:
        return [{"type":"检索中断","source":url,"excerpt":str(exc)}]
