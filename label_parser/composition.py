"""Excel-driven per-Barcode compositions; preserve original PDF graphics."""
from dataclasses import dataclass
from pathlib import Path
from collections import defaultdict
import fitz
import re,zipfile
import xml.etree.ElementTree as ET
from .prodsheet import ProductionRow
from .workflow import role

SLOTS={'MAIN':(71.76,106.44),'COMPO2':(71.76,305.64),'COMPO1':(71.76,504.85),'COMPO3':(351.40,105.31),'CARE':(351.40,304.51)}
# MAIN and CARE always exist; COMPO联 is optional and may appear zero or more times.
REQUIRED=('MAIN','CARE')
OPTIONAL=('COMPO1','COMPO2','COMPO3')
# Reference layout in reading order (left→right, top→bottom); absent labels collapse forward.
LAYOUT=('MAIN','COMPO3','COMPO2','CARE','COMPO1')
POSITIONS=[SLOTS[kind] for kind in LAYOUT]


def packed_slots(kinds):
    """Drop absent roles and fill the reference layout in reading order, leaving no gaps."""
    present=set(kinds)
    ordered=[kind for kind in LAYOUT if kind in present]
    return {kind:POSITIONS[index] for index,kind in enumerate(ordered)}

@dataclass
class Composition:
    row: ProductionRow
    matches: list
    missing: list[str]


def sorted_rows(rows):
    sizes={'XXS':0,'XS':1,'S':2,'M':3,'L':4,'XL':5,'XXL':6,'XXXL':7}
    return sorted(rows,key=lambda r:(r.model,r.color or r.txt2.rsplit('-',1)[0],100+int(r.size) if r.size.isdigit() else sizes.get(r.size,99),r.barcode))


def make_compositions(job,rows=None):
    rows=sorted_rows(rows if rows is not None else job.batch.details)
    index=defaultdict(list)
    for m in job.result.matches if job.result else []:
        if m.selected:index[(m.model,m.barcode,m.source)].append(m)
    items=[]
    sources=[p for p in job.sources if p in job.files_selected]
    present={role(p) for p in sources}
    missing_required=[kind for kind in REQUIRED if kind not in present]
    for row in rows:
        matches=[];missing=[]
        if not sources:missing.append('未选择标签来源文件')
        elif missing_required:missing.append('缺少必需标签文件：'+', '.join(missing_required))
        used=set()
        for path in sources:
            kind=role(path)
            if kind not in SLOTS:
                # Unrelated files do not block MAIN + CARE; malformed COMPO names still cannot be placed.
                if kind.startswith('COMPO'):missing.append(f'{Path(path).name} 没有对应版面位置')
                continue
            if kind in used:missing.append(f'{kind} 存在多个来源文件，无法确定唯一版面');continue
            used.add(kind)
            found=index[(row.model,row.barcode,path)]
            if len(found)>1:missing.append(f'{Path(path).name}：匹配 {len(found)} 条，应为 1 条');continue
            if not found:
                # MAIN/CARE are mandatory per row; a COMPO with no label for this row is simply absent.
                if kind not in OPTIONAL:missing.append(f'{Path(path).name}：匹配 0 条，应为 1 条')
                continue
            matches.extend(found)
        items.append(Composition(row,matches,missing))
    return items


def compose(item,documents=None):
    if item.missing:raise ValueError('；'.join(item.missing))
    out=fitz.open();p=out.new_page(width=612,height=792)
    owned=documents is None;documents={} if owned else documents
    try:
        slots=packed_slots(role(m.source) for m in item.matches)
        for m in item.matches:
            if m.source not in documents:documents[m.source]=fitz.open(m.source)
            src=documents[m.source];clip=fitz.Rect(m.rect);x,y=slots[role(m.source)]
            # All original objects remain untouched; only the source viewport and placement change.
            x-=1;y-=(clip.width-2)*.065
            target=fitz.Rect(x,y,x+clip.width,y+clip.height)
            if not p.rect.contains(target):raise ValueError('标签尺寸超出参考版式，无法原尺寸组合')
            p.show_pdf_page(target,src,m.page-1,clip=clip,keep_proportion=True)
        out.set_metadata({'title':item.row.txt2,'subject':item.row.barcode,'creator':'Label Studio 0.4 — source PDF composition'})
        return out
    except Exception:
        out.close();raise
    finally:
        if owned:
            for d in documents.values():d.close()


def write_excel(rows,source,output):
    """Write a portable workbook with bundled Python dependencies only."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Border, Side, Alignment
    output=Path(output).resolve()
    if output.exists():raise FileExistsError(f'文件已存在：{output}')
    output.parent.mkdir(parents=True,exist_ok=True)
    wb=Workbook();sheet=wb.active;sheet.title='生产明细'
    rows = sorted_rows(rows)
    color_in_c = bool(rows) and all(not r.txt1 for r in rows)
    extra_color = not color_in_c and any(r.color for r in rows)
    headers = ['Article','Size','Color' if color_in_c else 'TXT1','TXT2','Barcode','Quantity']
    if extra_color:
        headers.append('Color')
    sheet.append(headers)
    last=''
    for r in rows:
        group=(r.model, r.color or r.txt2.rsplit('-',1)[0])
        if last and group!=last:sheet.append([None]*6)
        # Explicit text type also prevents source cells being interpreted as formulas.
        sheet.append([r.article,str(r.size),r.color if color_in_c else r.txt1,r.txt2,str(r.barcode),r.quantity] + ([r.color] if extra_color else []))
        if extra_color:
            sheet.cell(sheet.max_row,7).data_type='s'
        for cell in list(sheet[sheet.max_row])[:5]:cell.data_type='s'
        last=group
    thin=Side(style='thin',color='DEE4EB')
    for row in sheet.iter_rows(min_col=1,max_col=len(headers)):
        sheet.row_dimensions[row[0].row].height=21
        for cell in row:
            cell.font=Font(name='Arial',size=11)
            cell.border=Border(left=thin,right=thin,top=thin,bottom=thin)
            cell.alignment=Alignment(vertical='center')
        row[1].number_format='@';row[4].number_format='@';row[5].number_format='0'
    for cell in sheet[1][:len(headers)]:
        cell.fill=PatternFill('solid',fgColor='416FBE');cell.font=Font(name='Arial',size=11,bold=True,color='FFFFFF')
    sheet.row_dimensions[1].height=27
    for col,width in [('A',20),('B',9),('C',24),('D',48),('E',24),('F',13)]:sheet.column_dimensions[col].width=width
    if extra_color:
        sheet.column_dimensions['G'].width=22
    sheet['H1']='来源：'+Path(source).name;sheet['H1'].data_type='s'
    sheet['H1'].font=Font(name='Arial',size=10,color='64748B');sheet.column_dimensions['H'].width=65
    sheet.freeze_panes='D2';sheet.sheet_view.showGridLines=False
    wb.save(output);wb.close()
    return output


def read_excel(path):
    """Read the exported six-column manifest, not the original in-memory ordering."""
    ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    rows=[]
    with zipfile.ZipFile(path) as z:
        shared=[]
        if 'xl/sharedStrings.xml' in z.namelist():
            shared=[''.join(n.itertext()) for n in ET.fromstring(z.read('xl/sharedStrings.xml')).findall('s:si',ns)]
        sheet=ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
        color_in_c = False
        for row in sheet.findall('s:sheetData/s:row',ns):
            values={}
            for c in row.findall('s:c',ns):
                col=re.sub('[0-9]','',c.attrib['r']);v=c.find('s:v',ns)
                if c.attrib.get('t')=='inlineStr':
                    inline=c.find('s:is',ns);value=''.join(inline.itertext()) if inline is not None else ''
                elif v is None:value=''
                elif c.attrib.get('t')=='s':value=shared[int(v.text)]
                else:value=v.text or ''
                values[col]=value
            if row.attrib['r']=='1':
                color_in_c = values.get('C') == 'Color'
                continue
            if not any(values.get(k) for k in 'ABCDEFG'):continue
            if not re.fullmatch(r'\d{13}',values.get('E','')):raise ValueError('Excel 中存在无效 Barcode')
            rows.append(ProductionRow(
                article=values.get('A',''), size=values.get('B',''),
                txt1='' if color_in_c else values.get('C',''), txt2=values.get('D',''),
                barcode=values['E'], quantity=int(float(values.get('F','0'))),
                color=values.get('C' if color_in_c else 'G',''),
            ))
    return rows


def safe_name(value):
    name=re.sub(r'[\\/:*?"<>|\x00-\x1f]','_',value).strip().strip('.')
    if not name:raise ValueError('TXT1/TXT2 为空，不能命名')
    return name


def _merge_pdf_entries(entries, output, title):
    """Merge only the explicit pages, preserving their given order and objects."""
    entries=list(entries);output=Path(output)
    if not entries:raise ValueError('没有可汇总的组合')
    if output.exists():raise FileExistsError(f'文件已存在：{output}')
    with fitz.open() as merged:
        toc=[]
        for row,path in entries:
            with fitz.open(path) as source:
                if len(source)!=1:raise ValueError(f'{row.txt2} 必须是单页组合 PDF')
                merged.insert_pdf(source)
            toc.append([1,row.txt2,len(merged)])
        merged.set_toc(toc)
        merged.set_metadata({'title':title,'creator':'LabelDesk — original PDF page merge'})
        output.parent.mkdir(parents=True,exist_ok=True)
        merged.save(output,garbage=4,deflate=True)
    return output


def export_summary(entries, output):
    """Per-model summary retains color/size sorting."""
    entries=list(entries)
    if not entries:raise ValueError('没有可汇总的组合')
    if len({r.model for r,_ in entries})!=1:raise ValueError('汇总文件只能包含同一个款号')
    paths={id(r):p for r,p in entries}
    ordered=sorted_rows([r for r,_ in entries])
    return _merge_pdf_entries([(r,paths[id(r)]) for r in ordered],output,ordered[0].model+'汇总PDF')


def export_excel_summary(excel, entries, output):
    """Across models, follow the workbook's physical row order, never re-sort."""
    entries=list(entries)
    def key(row):return row.txt1,row.txt2,row.barcode
    paths={key(r):p for r,p in entries}
    if len(paths)!=len(entries):raise ValueError('待汇总的组合明细重复')
    ordered=[];seen=set()
    for row in read_excel(excel):
        identity=key(row)
        if identity not in paths:continue
        if identity in seen:raise ValueError('Excel 中存在重复的组合明细')
        ordered.append((row,paths[identity]));seen.add(identity)
    if seen!=set(paths):raise ValueError('部分已导出组合在 Excel 中不存在，无法确定排序')
    return _merge_pdf_entries(ordered,output,'Excel顺序组合汇总')


def export_compositions(job,folder,barcodes,progress=print):
    from .review import require_exportable
    require_exportable(job.batch, acknowledged=getattr(job.batch,'review_acknowledged',False))
    folder=Path(folder)
    if folder.exists() and any(folder.iterdir()):raise FileExistsError('输出文件夹不是空目录，请选择新的目录')
    folder.mkdir(parents=True,exist_ok=True)
    # The sorted workbook is the authoritative intermediate for folders/names.
    excel=write_excel(job.batch.details,job.batch.source,folder/'ProdSheet_排序明细.xlsx')
    from .export_verification import verify_excel, verify_export
    selected, _ = verify_excel(job.batch, excel, barcodes)
    if not selected:raise ValueError('请先勾选需要导出的明细')
    items=make_compositions(job,selected)
    errors=[f'{i.row.txt2}：'+ '；'.join(i.missing) for i in items if i.missing]
    if errors:raise ValueError('已保留 Excel，但未导出不完整组合：\n'+'\n'.join(errors[:10]))
    targets=[folder/safe_name(i.row.model)/(safe_name(i.row.txt2)+'.pdf') for i in items]
    if len(set(targets))!=len(targets):raise ValueError('TXT2 文件名重复，未生成 PDF，请核对 Excel')
    groups=defaultdict(list)
    for item,target in zip(items,targets):groups[item.row.model].append((item.row,target))
    summaries={model:folder/safe_name(model)/(safe_name(model)+'汇总PDF.pdf') for model in groups}
    ordered_summary=folder/'排序汇总'/'Excel顺序组合汇总.pdf'
    all_paths=targets+list(summaries.values())+[ordered_summary]
    if len(set(all_paths))!=len(all_paths):raise ValueError('汇总文件名与组合文件名冲突')
    docs={}
    try:
        for index,(item,target) in enumerate(zip(items,targets)):
            target.parent.mkdir(parents=True,exist_ok=True)
            with compose(item,docs) as document:document.save(target,garbage=4,deflate=True)
            progress(f'导出组合 {index+1}/{len(items)} · {item.row.txt2}')
    finally:
        for d in docs.values():d.close()
    for model,entries in groups.items():
        export_summary(entries,summaries[model])
        progress(f'已生成 {model}汇总PDF · {len(entries)} 页')
    progress(f'正在按 Excel 行顺序汇总 {len(items)} 个组合…')
    export_excel_summary(excel,[(i.row,p) for i,p in zip(items,targets)],ordered_summary)
    progress(f'已生成排序汇总 · {len(items)} 页 · 每行一个组合')
    summary_checks=[(summaries[model],sorted_rows([r for r,_ in entries])) for model,entries in groups.items()]
    summary_checks.append((ordered_summary,selected))
    verify_export(job,excel,barcodes,items,targets,'combined',progress,summary_checks)
    return excel,targets
