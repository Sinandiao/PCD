#!/usr/bin/env python3
"""为四篇指定文章恢复五个仅以图片呈现的表格。

读取本地表格图片及对应 PDF，使用 Tesseract 和 pdftotext 生成 OCR
与表格侧文件，写入 data/processed/table_ocr；识别结果需要人工核查。"""
import re
import subprocess
from pathlib import Path
from PIL import Image, ImageFilter, ImageOps

ROOT = Path(__file__).resolve().parents[2]
IMAGES = ROOT/'data/fulltext/table_images'
OUT = ROOT/'data/processed/table_ocr'
SPEC = {
 'PMC7371369': [('T1',['NG2020013201t1.jpg'])],
 'PMC5566842': [('T1',['AJA-19-515-g001.jpg'])],
 'PMC8565470': [('BIO058812TB1',['biolopen-10-058812-i1.jpg']),('BIO058812TB2',['biolopen-10-058812-i2.jpg'])],
 'PMC8461892': [('Tab3',['12920_2021_1084_Tab3a_HTML.jpg','12920_2021_1084_Tab3b_HTML.jpg'])],
}


def section(text,start,end):
    a=text.index(start); b=text.index(end,a+len(start)); return text[a:b]


def markdown_grid(headers, rows):
    def line(items): return '| '+' | '.join(str(x).replace('|',r'\|') for x in items)+' |'
    return '\n'.join([line(headers),line(['---']*len(headers))]+[line(row) for row in rows])


def main():
    pdftext={}
    for pmc,tables in SPEC.items():
        dest=OUT/pmc;dest.mkdir(parents=True,exist_ok=True)
        result=subprocess.run(['pdftotext','-layout',str(IMAGES/pmc/'source.pdf'),'-'],capture_output=True,check=True,timeout=120)
        pdftext[pmc]=result.stdout.decode('utf-8','replace')
        for _,files in tables:
            for name in files:
                path=IMAGES/pmc/name;image=Image.open(path).convert('L');image=ImageOps.autocontrast(image)
                image=image.resize((image.width*3,image.height*3),Image.Resampling.LANCZOS).filter(ImageFilter.UnsharpMask(radius=2,percent=150,threshold=3))
                temp=dest/(path.stem+'.scaled.png');image.save(temp)
                try: subprocess.run(['tesseract',str(temp),str(dest/path.stem),'-l','eng','--psm','6','-c','preserve_interword_spaces=1','txt','tsv'],check=True,capture_output=True,timeout=120)
                finally: temp.unlink(missing_ok=True)
    # Tables with clearly separable PDF columns can be represented as Markdown.
    text=section(pdftext['PMC7371369'],'Age at diagnosis (y)','this observation, it was suggested')
    rows=[]
    for line in text.splitlines():
        parts=re.split(r'\s{2,}',line.strip())
        if len(parts)==8: rows.append(parts)
    if len(rows)!=13: raise ValueError(f'Unexpected disease table row count: {len(rows)}')
    data={('PMC7371369','T1'): markdown_grid(['Characteristic','A','B','C','D','E','F','G'],rows)}
    text=section(pdftext['PMC8565470'],'Majority protein IDs','stimuli in five larvae')
    rows=[]
    for line in text.splitlines()[1:]:
        parts=re.split(r'\s{2,}',line.strip())
        if len(parts)==6 and re.fullmatch(r'[A-Z0-9]{6,10}',parts[0]): rows.append(parts)
    if len(rows)!=26: raise ValueError(f'Unexpected protein table row count: {len(rows)}')
    data[('PMC8565470','BIO058812TB1')]=markdown_grid(['Protein ID','Gene','LFQ control','LFQ Dnaaf3','-log2 ratio','-log10 P value'],rows)
    text=section(pdftext['PMC8565470'],'Table 2. Dynein heavy chains in','maturation after cytoplasmic')
    rows=[]; group=''
    for line in text.splitlines():
        left=line[:74].strip()
        if left.startswith(('ODA','IDA (')): group=left
        fields=re.split(r'\s{2,}',left)
        if len(fields)==6 and re.fullmatch(r'[A-Z0-9]{6,10}',fields[0]): rows.append([group]+fields)
    if len(rows)!=8: raise ValueError(f'Unexpected dynein table row count: {len(rows)}')
    data[('PMC8565470','BIO058812TB2')]=markdown_grid(['Group','Protein accession','Gene','Human orthologue','Dynein complex','-log2 ratio','-log10 P value'],rows)
    text=section(pdftext['PMC5566842'],'Gene name       Full name','MIM: mendelian Inheritance')
    data[('PMC5566842','T1')]='```text\n'+text.strip()+'\n```'
    text=section(pdftext['PMC8461892'],'Table 3 Genetic testing results','ACMG variant classification for each variant is given in bold')
    text='\n'.join(line for line in text.replace('\f','\n').splitlines() if not line.startswith('Wheway et al. BMC Med Genomics'))
    if not re.search(r'^\s*21\s+N/A',text,re.M): raise ValueError('Incomplete 21-case table')
    data[('PMC8461892','Tab3')]='```text\n'+text.strip()+'\n```'
    for pmc,tables in SPEC.items():
        for table_id,files in tables:
            image_links='\n'.join(f'![Source table image]({{IMAGE_ROOT}}/{name})' for name in files)
            ocr_links=' · '.join(f'[{Path(name).stem} OCR]({{OCR_ROOT}}/{Path(name).stem}.txt)' for name in files)
            note=('**Table text:** The source images were processed with Tesseract; the text below is extracted from the matching publisher PDF text layer for better accuracy. '
                  'PDF text and column alignment may still contain errors; consult the images for definitive interpretation.\n\n')
            content=note+image_links+'\n\n'+data[(pmc,table_id)]+'\n\nRaw OCR: '+ocr_links+'\n'
            (OUT/pmc/(table_id+'.md')).write_text(content,encoding='utf-8')
            print(pmc,table_id,'written')

if __name__=='__main__': main()
