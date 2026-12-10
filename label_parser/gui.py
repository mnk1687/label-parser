"""Modern light desktop workspace for Excel-first per-barcode compositions."""
import queue,threading,copy,subprocess,sys,os
from pathlib import Path
from datetime import datetime
import tkinter as tk
from tkinter import ttk,filedialog,messagebox
import customtkinter as ctk
from PIL import Image,ImageTk
from . import __version__,updater
from .workflow import discover,recognize,role,explain
from .export_verification import verify_excel, save_report, completion_message
from .categories import KINDS,category_preview,export_categories
from .composition import sorted_rows,make_compositions,compose,write_excel,export_compositions
from .review import confirmation_text, review_summary
from .po_tracking import convert_targets

FONT_FAMILY='Microsoft YaHei UI' if sys.platform=='win32' else 'PingFang SC'

BG='#F5F7FB';WHITE='#FFFFFF';INK='#17233B';MUTED='#738096';BLUE='#4269E1';LINE='#E7ECF3'
ctk.set_appearance_mode('light')

class App:
    def __init__(self,root):
        self.root=root;self.jobs=[];self.events=queue.Queue();self.working=False;self.updating=False;self.available_update=None;self.prompted_version=None
        self.selected={};self.items=[];self.visible=[];self.preview_cache={};self.photo=None;self.last_folder=None;self.category_page=0;self.category_image=None
        self.po_targets=[];self.po_output=Path.cwd()/'输出数据';self.po_running=False
        root.title('LabelDesk · 生产标签');root.geometry('1450x920');root.minsize(1180,760);root.configure(fg_color=BG)
        root.grid_rowconfigure(0,weight=1);root.grid_columnconfigure(1,weight=1)
        self.font=ctk.CTkFont(family=FONT_FAMILY,size=13)
        side=ctk.CTkFrame(root,width=210,corner_radius=0,fg_color=WHITE);side.grid(row=0,column=0,sticky='nsew');side.grid_propagate(False);self.side=side
        ctk.CTkLabel(side,text='LabelDesk',text_color=INK,font=ctk.CTkFont(size=27,weight='bold')).pack(anchor='w',padx=24,pady=(30,0))
        ctk.CTkLabel(side,text='生产标签工作台',text_color=MUTED,font=self.font).pack(anchor='w',padx=24,pady=(2,10))
        self.button(side,'←  返回首页',self.show_home,False).pack(fill='x',padx=18,pady=(0,16))
        self.import_btn=self.button(side,'＋  导入整批 PDF',self.choose_files);self.import_btn.pack(fill='x',padx=18)
        self.folder_btn=self.button(side,'选择批次文件夹',self.choose_folder,False);self.folder_btn.pack(fill='x',padx=18,pady=8)
        self.clear_btn=self.button(side,'清除全部导入数据',self.clear_imports,False);self.clear_btn.pack(fill='x',padx=18,pady=(0,8))
        ctk.CTkLabel(side,text='当前批次',text_color=MUTED,font=self.font).pack(anchor='w',padx=24,pady=(25,5))
        self.batch_choice=ctk.CTkOptionMenu(side,values=['尚未导入'],command=self.change_job,width=170,fg_color='#EEF2FC',button_color='#E3EAFB',text_color=INK);self.batch_choice.pack(padx=18,fill='x')
        ctk.CTkLabel(side,text='输出流程',text_color=MUTED,font=self.font).pack(anchor='w',padx=24,pady=(32,5))
        for label in ['01   整理 ProdSheet 明细','02   核对 Barcode 组合','03   款号文件夹 / TXT2 PDF']:
            ctk.CTkLabel(side,text=label,text_color=INK,font=ctk.CTkFont(size=12),anchor='w').pack(fill='x',padx=24,pady=7)
        ctk.CTkLabel(side,text='源文件保持不变\n原生 PDF 内容直接组合',justify='left',text_color=MUTED,font=ctk.CTkFont(size=11)).pack(side='bottom',anchor='w',padx=24,pady=26)
        update_bar=ctk.CTkFrame(side,fg_color='transparent');update_bar.pack(side='bottom',fill='x',padx=18,pady=(0,4))
        self.update_btn=self.button(update_bar,'检查更新',self.check_updates,False);self.update_btn.pack(fill='x')
        ctk.CTkLabel(update_bar,text=f'当前版本 v{__version__}',text_color=MUTED,font=ctk.CTkFont(size=11),anchor='w').pack(fill='x',pady=(5,0))
        main=ctk.CTkFrame(root,fg_color='transparent');main.grid(row=0,column=1,sticky='nsew',padx=26,pady=24);main.grid_columnconfigure(0,weight=1);main.grid_rowconfigure(4,weight=1);self.main=main
        head=ctk.CTkFrame(main,fg_color='transparent');head.grid(row=0,column=0,sticky='ew')
        self.head_title=ctk.CTkLabel(head,text='明细与组合',font=ctk.CTkFont(size=27,weight='bold'),text_color=INK);self.head_title.pack(side='left')
        self.export_btn=self.button(head,'导出所选组合',self.save);self.export_btn.pack(side='right')
        self.excel_btn=self.button(head,'导出排序 Excel',self.save_excel,False);self.excel_btn.pack(side='right',padx=10)
        self.summary=tk.StringVar(value='导入生产单与标签文件，自动整理为可核对的生产明细。')
        ctk.CTkLabel(main,textvariable=self.summary,text_color=MUTED,font=self.font,anchor='w').grid(row=1,column=0,sticky='ew',pady=(3,18))
        self.feature_tabs=ctk.CTkSegmentedButton(main,values=['组合导出','分类排序'],command=self.switch_feature,selected_color=BLUE,font=self.font,height=38)
        self.feature_tabs.grid(row=2,column=0,sticky='w',pady=(0,12));self.feature_tabs.set('组合导出')
        filters=ctk.CTkFrame(main,fg_color=WHITE,corner_radius=12);filters.grid(row=3,column=0,sticky='ew',pady=(0,14))
        self.search=ctk.CTkEntry(filters,placeholder_text='搜索 款号、颜色、TXT2 或 Barcode',width=270,height=38,border_width=0,fg_color='#F3F5F9',font=self.font);self.search.pack(side='left',padx=14,pady=12);self.search.bind('<KeyRelease>',lambda e:self.render_rows())
        self.model_filter=ctk.CTkOptionMenu(filters,values=['全部款号'],width=200,command=lambda v:self.render_rows(),fg_color='#F3F5F9',button_color='#E7ECF4',text_color=INK);self.model_filter.pack(side='left',padx=5)
        self.button(filters,'勾选当前筛选',lambda:self.select_visible(True),False).pack(side='left',padx=8)
        self.button(filters,'清空勾选',lambda:self.select_visible(False),False).pack(side='left')
        self.count=tk.StringVar(value='已选 0 条');ctk.CTkLabel(filters,textvariable=self.count,text_color=MUTED,font=self.font).pack(side='right',padx=14)
        self.filters=filters
        body=ctk.CTkFrame(main,fg_color='transparent');body.grid(row=4,column=0,sticky='nsew');body.grid_rowconfigure(0,weight=1);body.grid_columnconfigure(0,weight=3);body.grid_columnconfigure(1,weight=2)
        tablecard=ctk.CTkFrame(body,fg_color=WHITE,corner_radius=14);tablecard.grid(row=0,column=0,sticky='nsew',padx=(0,14));tablecard.grid_columnconfigure(0,weight=1);tablecard.grid_rowconfigure(1,weight=1)
        ctk.CTkLabel(tablecard,text='生产明细   /   按款号 · 颜色 · 尺码排序',text_color=INK,font=ctk.CTkFont(size=14,weight='bold'),anchor='w').grid(row=0,column=0,sticky='ew',padx=16,pady=14)
        holder=ctk.CTkFrame(tablecard,fg_color=WHITE,corner_radius=0);holder.grid(row=1,column=0,sticky='nsew',padx=12,pady=(0,12));holder.grid_columnconfigure(0,weight=1);holder.grid_rowconfigure(0,weight=1)
        style=ttk.Style();style.theme_use('clam');style.configure('Modern.Treeview',font=(FONT_FAMILY,11),rowheight=36,background=WHITE,fieldbackground=WHITE,foreground=INK,borderwidth=0,relief='flat');style.configure('Modern.Treeview.Heading',font=(FONT_FAMILY,10,'bold'),background='#F5F7FB',foreground=MUTED,borderwidth=0,padding=8,relief='flat');style.map('Modern.Treeview',background=[('selected','#EDF2FF')],foreground=[('selected',INK)])
        self.table=ttk.Treeview(holder,style='Modern.Treeview',columns=['pick','size','txt1','color','txt2','barcode','quantity','status'],show='headings',selectmode='browse')
        for col,text,width in [('pick','选择',45),('size','Size',50),('txt1','款号',135),('color','Color',100),('txt2','TXT2 / 文件名',210),('barcode','Barcode',140),('quantity','数量',55),('status','组合',70)]:self.table.heading(col,text=text);self.table.column(col,width=width,minwidth=40,stretch=False)
        self.table.tag_configure('alternate',background='#FAFBFD');self.table.tag_configure('missing',foreground='#C17D2D')
        y=ttk.Scrollbar(holder,command=self.table.yview);x=ttk.Scrollbar(holder,orient='horizontal',command=self.table.xview);self.table.configure(yscrollcommand=y.set,xscrollcommand=x.set)
        self.table.grid(row=0,column=0,sticky='nsew');y.grid(row=0,column=1,sticky='ns');x.grid(row=1,column=0,sticky='ew')
        self.table.bind('<<TreeviewSelect>>',self.show_item);self.table.bind('<ButtonRelease-1>',self.check_click);self.table.bind('<space>',lambda e:self.toggle_row())
        previewcard=ctk.CTkFrame(body,fg_color=WHITE,corner_radius=14);previewcard.grid(row=0,column=1,sticky='nsew');previewcard.grid_columnconfigure(0,weight=1);previewcard.grid_rowconfigure(2,weight=1)
        self.preview_title=tk.StringVar(value='组合预览')
        ctk.CTkLabel(previewcard,textvariable=self.preview_title,font=ctk.CTkFont(size=15,weight='bold'),text_color=INK,anchor='w').grid(row=0,column=0,padx=18,pady=(16,8),sticky='ew')
        self.view_mode=ctk.CTkSegmentedButton(previewcard,values=['组合预览','关联来源'],command=self.switch_view,selected_color=BLUE,font=self.font);self.view_mode.grid(row=1,column=0,padx=16,pady=(0,12),sticky='ew');self.view_mode.set('组合预览')
        self.canvas=tk.Canvas(previewcard,bg='#F2F4F8',highlightthickness=0,width=330,height=410);self.canvas.grid(row=2,column=0,sticky='nsew',padx=16,pady=(0,12));self.canvas.bind('<Configure>',self.draw_preview)
        self.trace=ctk.CTkTextbox(previewcard,fg_color='#F8FAFC',text_color=INK,font=self.font,wrap='word');self.trace.grid(row=2,column=0,sticky='nsew',padx=16,pady=(0,12));self.trace.grid_remove()
        self.category_controls=ctk.CTkFrame(previewcard,fg_color='transparent')
        self.category_controls.grid(row=1,column=0,padx=16,pady=(0,12),sticky='ew');self.category_controls.grid_remove()
        self.kind_choice=ctk.CTkOptionMenu(self.category_controls,values=list(KINDS),width=100,command=lambda _:self.refresh_category(),fg_color=BLUE);self.kind_choice.pack(side='left')
        self.prev_page=ctk.CTkButton(self.category_controls,text='‹',width=32,command=lambda:self.move_category(-1));self.prev_page.pack(side='left',padx=(8,3))
        self.page_label=ctk.CTkLabel(self.category_controls,text='0 / 0',text_color=MUTED);self.page_label.pack(side='left',padx=4)
        self.next_page=ctk.CTkButton(self.category_controls,text='›',width=32,command=lambda:self.move_category(1));self.next_page.pack(side='left',padx=3)
        self.path_text=tk.StringVar(value='款号文件夹 / TXT2.pdf')
        ctk.CTkLabel(previewcard,textvariable=self.path_text,text_color=MUTED,font=ctk.CTkFont(size=11),wraplength=330,justify='left',anchor='w').grid(row=3,column=0,sticky='ew',padx=18,pady=(0,14))
        bottom=ctk.CTkFrame(main,fg_color='transparent');bottom.grid(row=5,column=0,sticky='ew',pady=(14,0));self.body=body;self.bottom=bottom
        self.status=tk.StringVar(value='等待导入 · 不改变原文件，不再栅格化整个标签')
        ctk.CTkLabel(bottom,textvariable=self.status,text_color=MUTED,font=ctk.CTkFont(size=12),anchor='w',wraplength=850).pack(side='left')
        self.open_btn=self.button(bottom,'打开输出目录',lambda:self.open_path(self.last_folder),False);self.open_btn.pack(side='right')
        self.progress=ctk.CTkProgressBar(main,height=3,progress_color=BLUE);self.progress.grid(row=6,column=0,sticky='ew',pady=(10,0));self.progress.set(0)
        self.build_home_page()
        self.build_po_page()
        self.show_home()
        self.busy(False);root.after(100,self.poll);root.after(4000,lambda:self.check_updates(silent=True))

    def build_home_page(self):
        self.home_frame=ctk.CTkFrame(self.root,fg_color=BG,corner_radius=0)
        self.home_frame.grid(row=0,column=0,columnspan=2,sticky='nsew')
        self.home_frame.grid_columnconfigure(0,weight=1);self.home_frame.grid_rowconfigure(0,weight=1)
        content=ctk.CTkFrame(self.home_frame,fg_color='transparent');content.grid(row=0,column=0,sticky='nsew')
        content.grid_columnconfigure(0,weight=1);content.grid_rowconfigure(0,weight=1);content.grid_rowconfigure(4,weight=1)

        top=ctk.CTkFrame(content,fg_color='transparent');top.grid(row=1,column=0)
        ctk.CTkLabel(top,text='LabelDesk',text_color=INK,font=ctk.CTkFont(size=42,weight='bold')).pack()
        ctk.CTkLabel(top,text='选择要使用的功能',text_color=MUTED,font=ctk.CTkFont(size=14)).pack(pady=(4,0))

        cards=ctk.CTkFrame(content,fg_color='transparent');cards.grid(row=2,column=0,pady=(34,0))

        card1=ctk.CTkFrame(cards,fg_color=WHITE,corner_radius=16,border_width=1,border_color=LINE,width=380,height=280);card1.grid(row=0,column=0,padx=(0,16));card1.grid_propagate(False)
        ctk.CTkLabel(card1,text='PRODSHEET · 标签',text_color=BLUE,font=ctk.CTkFont(size=12,weight='bold'),anchor='w').pack(fill='x',padx=24,pady=(22,6))
        ctk.CTkLabel(card1,text='生产标签识别',text_color=INK,font=ctk.CTkFont(size=22,weight='bold'),anchor='w').pack(fill='x',padx=24)
        ctk.CTkLabel(card1,text='导入 ProdSheet 与标签 PDF，生成排序 Excel、组合 PDF 或分类排序 PDF。',text_color=MUTED,font=self.font,anchor='w',justify='left',wraplength=320).pack(fill='x',padx=24,pady=(10,0))
        self.button(card1,'进入生产标签',self.enter_prod).pack(side='bottom',fill='x',padx=24,pady=(0,22))

        card2=ctk.CTkFrame(cards,fg_color=WHITE,corner_radius=16,border_width=1,border_color=LINE,width=380,height=280);card2.grid(row=0,column=1,padx=(16,0));card2.grid_propagate(False)
        ctk.CTkLabel(card2,text='PURCHASE ORDER · EXCEL',text_color=BLUE,font=ctk.CTkFont(size=12,weight='bold'),anchor='w').pack(fill='x',padx=24,pady=(22,6))
        ctk.CTkLabel(card2,text='采购单转 Excel',text_color=INK,font=ctk.CTkFont(size=22,weight='bold'),anchor='w').pack(fill='x',padx=24)
        ctk.CTkLabel(card2,text='导入采购单 PDF，生成 11 列跟踪 Excel：CUS、S/NO- TP、PI、So、OS、ITEM、Type、color、SIZE、UPC、QUANTITY。',text_color=MUTED,font=self.font,anchor='w',justify='left',wraplength=320).pack(fill='x',padx=24,pady=(10,0))
        self.button(card2,'进入采购单转 Excel',self.enter_po).pack(side='bottom',fill='x',padx=24,pady=(0,22))

        ctk.CTkLabel(content,text=f'LabelDesk v{__version__}',text_color=MUTED,font=ctk.CTkFont(size=11)).grid(row=3,column=0,pady=(28,0))
        self.home_frame.grid_remove()

    def build_po_page(self):
        self.po_page=ctk.CTkFrame(self.root,fg_color=BG,corner_radius=0)
        self.po_page.grid(row=0,column=0,columnspan=2,sticky='nsew')
        self.po_page.grid_columnconfigure(0,weight=1);self.po_page.grid_rowconfigure(1,weight=1)
        header=ctk.CTkFrame(self.po_page,fg_color='transparent');header.grid(row=0,column=0,sticky='ew',padx=30,pady=(18,10))
        self.button(header,'←  返回首页',self.show_home,False).pack(side='left')
        ctk.CTkLabel(header,text='采购单 PDF → 跟踪 Excel',text_color=INK,font=ctk.CTkFont(size=25,weight='bold')).pack(side='left',padx=16)

        content=ctk.CTkFrame(self.po_page,fg_color=WHITE,corner_radius=14);content.grid(row=1,column=0,sticky='nsew',padx=30,pady=(0,24));content.grid_columnconfigure(0,weight=1);content.grid_rowconfigure(4,weight=1)
        ctk.CTkLabel(content,text='从采购单 PDF 直接生成 11 列 Excel：CUS、S/NO- TP、PI、So、OS、ITEM、Type、color、SIZE、UPC、QUANTITY。color 优先取 LABEL CODE / ANF CODE 行；文字层不可用或数量校验失败时自动使用 OCR 兜底，并在日志中提示核对。',text_color=MUTED,font=self.font,anchor='w',wraplength=1100,justify='left').grid(row=0,column=0,sticky='ew',padx=22,pady=(18,6))

        input_card=ctk.CTkFrame(content,fg_color='#F8FAFD',corner_radius=12);input_card.grid(row=1,column=0,sticky='ew',padx=22,pady=(10,10));input_card.grid_columnconfigure(0,weight=1)
        ctk.CTkLabel(input_card,text='输入',text_color=INK,font=ctk.CTkFont(size=13,weight='bold'),anchor='w').grid(row=0,column=0,sticky='ew',padx=14,pady=(10,2))
        input_actions=ctk.CTkFrame(input_card,fg_color='transparent');input_actions.grid(row=1,column=0,sticky='ew',padx=14,pady=(0,2))
        self.button(input_actions,'选择 PDF 文件',self.choose_po_files,False).pack(side='left')
        self.button(input_actions,'选择文件夹',self.choose_po_folder,False).pack(side='left',padx=8)
        self.po_input_text=tk.StringVar(value='尚未选择 PDF 或文件夹')
        ctk.CTkLabel(input_card,textvariable=self.po_input_text,text_color=MUTED,font=ctk.CTkFont(size=11),anchor='w',wraplength=1100).grid(row=2,column=0,sticky='ew',padx=14,pady=(2,12))

        output_card=ctk.CTkFrame(content,fg_color='#F8FAFD',corner_radius=12);output_card.grid(row=2,column=0,sticky='ew',padx=22,pady=(0,10));output_card.grid_columnconfigure(0,weight=1)
        ctk.CTkLabel(output_card,text='输出目录',text_color=INK,font=ctk.CTkFont(size=13,weight='bold'),anchor='w').grid(row=0,column=0,sticky='ew',padx=14,pady=(10,2))
        output_actions=ctk.CTkFrame(output_card,fg_color='transparent');output_actions.grid(row=1,column=0,sticky='ew',padx=14,pady=(0,12))
        self.po_output_text=tk.StringVar(value=str(self.po_output))
        ctk.CTkLabel(output_actions,textvariable=self.po_output_text,text_color=MUTED,font=ctk.CTkFont(size=11),anchor='w',wraplength=760).pack(side='left')
        self.po_run_btn=self.button(output_actions,'开始生成 Excel',self.run_po_export);self.po_run_btn.pack(side='right')
        self.button(output_actions,'选择输出目录',self.choose_po_output,False).pack(side='right',padx=8)

        self.po_status=tk.StringVar(value='等待选择 PDF')
        ctk.CTkLabel(content,textvariable=self.po_status,text_color=MUTED,font=self.font,anchor='w').grid(row=3,column=0,sticky='ew',padx=24,pady=(0,6))
        self.po_log=ctk.CTkTextbox(content,fg_color='#F8FAFC',text_color=INK,font=ctk.CTkFont(family=FONT_FAMILY,size=12),wrap='word')
        self.po_log.grid(row=4,column=0,sticky='nsew',padx=22,pady=(0,10));self.po_log.configure(state='disabled')
        bottom=ctk.CTkFrame(content,fg_color='transparent');bottom.grid(row=5,column=0,sticky='ew',padx=22,pady=(0,16))
        self.button(bottom,'打开输出目录',self.open_po_output,False).pack(side='left')
        self.button(bottom,'清空日志',self.clear_po_log,False).pack(side='left',padx=8)
        ctk.CTkLabel(bottom,text='源 PDF 不改动；同名输出文件会被覆盖。',text_color=MUTED,font=ctk.CTkFont(size=11)).pack(side='right')
        self.po_page.grid_remove()

    def show_home(self):
        self.side.grid_remove();self.main.grid_remove();self.po_page.grid_remove()
        self.home_frame.grid()
        self.root.title('LabelDesk')

    def enter_prod(self):
        self.home_frame.grid_remove();self.po_page.grid_remove()
        self.side.grid();self.main.grid()
        self.root.title('LabelDesk · 生产标签')
        if self.current():self.change_job()
        else:self.summary.set('导入生产单与标签文件，自动整理为可核对的生产明细。')
        self.busy(self.working)

    def enter_po(self):
        self.home_frame.grid_remove();self.side.grid_remove();self.main.grid_remove()
        self.po_page.grid()
        self.root.title('LabelDesk · 采购单转 Excel')

    def button(self,parent,text,command,primary=True):
        return ctk.CTkButton(parent,text=text,command=command,height=38,corner_radius=9,font=self.font,fg_color=BLUE if primary else '#EDF1F8',hover_color='#3659C8' if primary else '#E1E8F3',text_color='white' if primary else INK)

    def current(self):
        value=self.batch_choice.get()
        return next((j for j in self.jobs if f'{j.name} · {j.key[:4]}'==value),None)

    def busy(self,on):
        self.working=on
        for b in [self.import_btn,self.folder_btn]:b.configure(state='disabled' if on else 'normal')
        self.batch_choice.configure(state='normal' if self.jobs and not on else 'disabled')
        self.clear_btn.configure(state='normal' if self.jobs and not on else 'disabled')
        self.open_btn.configure(state='normal' if self.last_folder else 'disabled')
        self.excel_btn.configure(state='normal' if self.current() and not on else 'disabled')
        selected=len(self.selected.get(self.current().key,set())) if self.current() else 0
        label='导出分类排序 PDF' if self.feature_tabs.get()=='分类排序' else '导出所选组合'
        self.export_btn.configure(state='normal' if selected and not on else 'disabled',text=f'{label}（{selected}）' if selected else label)
        self.feature_tabs.configure(state='disabled' if on else 'normal')
        if on:self.progress.configure(mode='indeterminate');self.progress.start()
        else:self.progress.stop();self.progress.configure(mode='determinate');self.progress.set(0)

    def clear_imports(self):
        if self.working:
            return
        self.jobs.clear();self.selected.clear();self.items.clear();self.visible.clear()
        self.preview_cache.clear();self.photo=None;self.category_image=None
        self.category_page=0;self.last_folder=None
        self.batch_choice.configure(values=['尚未导入']);self.batch_choice.set('尚未导入')
        self.search.delete(0,'end')
        self.model_filter.configure(values=['全部款号']);self.model_filter.set('全部款号')
        self.table.delete(*self.table.get_children());self.canvas.delete('all')
        self.trace.configure(state='normal');self.trace.delete('1.0','end');self.trace.configure(state='disabled')
        self.view_mode.set('组合预览');self.feature_tabs.set('组合导出');self.switch_feature('组合导出')
        self.category_controls.grid_remove();self.view_mode.grid();self.switch_view('组合预览')
        self.kind_choice.set(next(iter(KINDS)))
        self.page_label.configure(text='0 / 0')
        self.prev_page.configure(state='disabled');self.next_page.configure(state='disabled')
        self.count.set('已选 0 条');self.preview_title.set('组合预览')
        self.path_text.set('款号文件夹 / TXT2.pdf')
        self.summary.set('导入生产单与标签文件，自动整理为可核对的生产明细。')
        self.status.set('已清除全部导入数据，可重新导入批次。源文件和已导出文件保留。')
        self.busy(False)

    def choose_files(self):
        paths=filedialog.askopenfilenames(title='选择 ProdSheet 和标签 PDF（新版可单独导入生产单）',filetypes=[('PDF','*.pdf')])
        if paths:self.load(paths)

    def choose_folder(self):
        path=filedialog.askdirectory(title='选择批次文件夹')
        if path:self.load([path])

    def load(self,paths):
        self.busy(True)
        def worker():
            try:
                jobs,issues=discover(paths,self.message)
                for job in jobs:recognize(job,self.message)
                self.events.put(('loaded',(jobs,issues)))
            except Exception as e:self.events.put(('error',str(e)))
        threading.Thread(target=worker,daemon=True).start()

    def message(self,text):self.events.put(('progress',text))

    def change_job(self,value=None):
        job=self.current()
        if not job:return
        self.items=make_compositions(job);self.selected.setdefault(job.key,set());self.preview_cache={}
        models=sorted(job.batch.models);self.model_filter.configure(values=['全部款号']+models);self.model_filter.set('全部款号')
        self.summary.set(f'{job.name}   /   {len(models)} 个款号   ·   {len(self.items)} 条生产明细   ·   {len(job.sources)} 份标签文件')
        if getattr(job.batch, 'verification', []):
            self.summary.set(self.summary.get()+'   ·   ProdSheet 已完成 OCR 复核')
        if not job.sources:
            self.summary.set(self.summary.get()+'   ·   可导出 Excel，生成标签 PDF 需同时导入 MAIN 和 CARE')
        notice=review_summary(job.batch)
        if notice:self.summary.set(self.summary.get()+'   ·   '+notice)
        self.render_rows();self.busy(False)

    def render_rows(self):
        self.table.delete(*self.table.get_children());job=self.current()
        if not job:return
        query=self.search.get().strip().upper();model=self.model_filter.get();self.visible=[]
        for i,item in enumerate(self.items):
            r=item.row
            if model!='全部款号' and r.model!=model:continue
            if query and query not in (r.model+' '+r.color+' '+r.txt2+' '+r.barcode).upper():continue
            self.visible.append(i);tags=('missing',) if item.missing else (('alternate',) if len(self.visible)%2==0 else ())
            self.table.insert('','end',iid=str(i),values=('☑' if r.barcode in self.selected[job.key] else '☐',r.size,r.model,r.color,r.txt2,r.barcode,r.quantity,'待检查' if item.missing else f'{len(item.matches)} 个标签'),tags=tags)
        self.count.set(f'已选 {len(self.selected[job.key])} 条')
        if self.visible:self.table.selection_set(str(self.visible[0]))
        else:self.canvas.delete('all')
        if self.feature_tabs.get()=='分类排序':self.refresh_category()

    def check_click(self,event):
        if self.table.identify_column(event.x)=='#1' and self.table.identify_row(event.y):self.toggle_row()

    def toggle_row(self):
        if self.working:return
        job=self.current();ids=self.table.selection()
        if not job or not ids:return
        item=self.items[int(ids[0])]
        if item.missing:messagebox.showwarning('组合不完整','\n'.join(item.missing));return
        selected=self.selected[job.key];code=item.row.barcode
        if code in selected:selected.remove(code)
        else:selected.add(code)
        values=list(self.table.item(ids[0],'values'));values[0]='☑' if code in selected else '☐';self.table.item(ids[0],values=values)
        self.count.set(f'已选 {len(selected)} 条');self.busy(False)
        if self.feature_tabs.get()=='分类排序':self.refresh_category()
        return 'break'

    def select_visible(self,on):
        if self.working or not self.current():return
        chosen=self.selected[self.current().key]
        if on:chosen.update(self.items[i].row.barcode for i in self.visible if not self.items[i].missing)
        else:chosen.clear()
        self.render_rows();self.busy(False)
        if self.feature_tabs.get()=='分类排序':self.refresh_category()

    def switch_feature(self,value):
        self.category_page=0
        if value=='分类排序':
            self.view_mode.grid_remove();self.category_controls.grid();self.trace.grid_remove();self.canvas.grid()
        else:
            self.category_controls.grid_remove();self.view_mode.grid();self.switch_view(self.view_mode.get());self.show_item()
        if self.current():self.change_job()
        else:self.summary.set('导入生产单与标签文件，自动整理为可核对的生产明细。')
        self.busy(self.working)

    def category_items(self):
        job=self.current()
        if not job:return []
        chosen=self.selected.get(job.key,set())
        return [i for n,i in enumerate(self.items) if not i.missing and (i.row.barcode in chosen if chosen else n in self.visible)]

    def move_category(self,delta):
        self.category_page+=delta;self.refresh_category()

    def refresh_category(self):
        items=self.category_items();pages=(len(items)+5)//6
        self.category_page=max(0,min(self.category_page,max(0,pages-1)))
        self.page_label.configure(text=f'{self.category_page+1 if pages else 0} / {pages}')
        self.prev_page.configure(state='normal' if self.category_page>0 else 'disabled');self.next_page.configure(state='normal' if self.category_page+1<pages else 'disabled')
        kind=self.kind_choice.get();self.preview_title.set(kind+' · 六个一页预览');self.category_image=None
        self.path_text.set(f'{kind.lower()}排序PDF.pdf\nA4 · 2 列 × 3 行 · 左到右、上到下\n'+('预览已勾选明细' if self.current() and self.selected.get(self.current().key) else '尚未勾选：预览当前筛选明细'))
        if items:
            try:
                with category_preview(items[self.category_page*6:self.category_page*6+6],kind) as doc:
                    pix=doc[0].get_pixmap(dpi=100);self.category_image=Image.frombytes('RGB',(pix.width,pix.height),pix.samples)
            except ValueError as e:self.path_text.set(str(e))
        self.draw_preview()

    def switch_view(self,value):
        if value=='组合预览':self.trace.grid_remove();self.canvas.grid()
        else:self.canvas.grid_remove();self.trace.grid()

    def show_item(self,event=None):
        if self.feature_tabs.get()=='分类排序':
            self.refresh_category();return
        ids=self.table.selection()
        if not ids:return
        item=self.items[int(ids[0])];r=item.row
        self.preview_title.set(f'{r.model}  /  {r.size}')
        self.path_text.set(f'{r.model}/\n{r.txt2}.pdf\nBarcode  {r.barcode}')
        self.trace.configure(state='normal');self.trace.delete('1.0','end')
        if item.missing:self.trace.insert('end','组合不完整：\n'+'\n'.join(item.missing))
        elif item.matches:self.trace.insert('end',explain(self.current(),item.matches[0]))
        self.trace.configure(state='disabled')
        if r.barcode not in self.preview_cache and not item.missing:
            with compose(item) as doc:
                pix=doc[0].get_pixmap(dpi=110);self.preview_cache[r.barcode]=Image.frombytes('RGB',(pix.width,pix.height),pix.samples)
        self.draw_preview()

    def draw_preview(self,event=None):
        ids=self.table.selection();self.canvas.delete('all')
        if self.feature_tabs.get()=='分类排序':im=self.category_image
        elif ids:im=self.preview_cache.get(self.items[int(ids[0])].row.barcode)
        else:return
        if im is None:return
        im=im.copy();im.thumbnail((max(50,self.canvas.winfo_width()-20),max(50,self.canvas.winfo_height()-20)))
        self.photo=ImageTk.PhotoImage(im);self.canvas.create_image(self.canvas.winfo_width()/2,self.canvas.winfo_height()/2,image=self.photo)

    def confirm_review(self,batch,action):
        items=list(getattr(batch,'review_items',[]))
        if not items or getattr(batch,'review_acknowledged',False):return True
        if not messagebox.askyesno('核对结果待确认',confirmation_text(batch,action)):return False
        batch.review_acknowledged=True
        return True

    def save_excel(self):
        job=self.current()
        if not job:return
        path=filedialog.asksaveasfilename(title='保存排序明细',initialfile=job.name+'_排序明细.xlsx',defaultextension='.xlsx',filetypes=[('Excel','*.xlsx')])
        if not path:return
        job=copy.deepcopy(job)
        if not self.confirm_review(job.batch,'导出排序 Excel'):return
        self.busy(True)
        def worker():
            try:
                write_excel(job.batch.details,job.batch.source,path)
                _,report=verify_excel(job.batch,path)
                report['status']='passed';report['scope']='仅导出 Excel'
                save_report(report,Path(path).with_name(Path(path).stem+'_核对报告'))
                self.events.put(('excel',(Path(path),report)))
            except Exception as e:self.events.put(('error',str(e)))
        threading.Thread(target=worker,daemon=True).start()

    def save(self):
        job=self.current()
        if not job or not self.selected[job.key]:return
        category=self.feature_tabs.get()=='分类排序'
        directory=filedialog.askdirectory(title='选择分类排序输出目录' if category else '选择组合输出目录：款号文件夹 / TXT2.pdf')
        if not directory:return
        folder=Path(directory)/(job.name+('_分类排序_' if category else '_')+datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
        job=copy.deepcopy(job)
        if not self.confirm_review(job.batch,'导出'):return
        codes=set(self.selected[job.key]);self.busy(True)
        def worker():
            try:
                if category:
                    excel,paths=export_categories(job,folder,codes,self.message)
                    self.events.put(('categories_saved',(folder,len(codes),len(paths))))
                else:
                    excel,paths=export_compositions(job,folder,codes,self.message)
                    self.events.put(('saved',(folder,len(paths),len({p.parent for p in paths}))))
            except Exception as e:self.events.put(('error',str(e)))
        threading.Thread(target=worker,daemon=True).start()

    def open_path(self,path):
        if not path:return
        if sys.platform=='darwin':subprocess.run(['open',str(path)],check=False)
        elif sys.platform=='win32':os.startfile(str(path))
        else:subprocess.run(['xdg-open',str(path)],check=False)

    def choose_po_files(self):
        paths=filedialog.askopenfilenames(title='选择采购单 PDF',filetypes=[('PDF','*.pdf')])
        if not paths:return
        self.po_targets=[Path(path) for path in paths]
        self.po_input_text.set(f'已选择 {len(paths)} 个 PDF')
        self.po_status.set('已选择 PDF，点击“开始生成 Excel”')

    def choose_po_folder(self):
        path=filedialog.askdirectory(title='选择包含 PO 文件夹的目录')
        if not path:return
        self.po_targets=[Path(path)]
        self.po_input_text.set(path)
        self.po_status.set('已选择目录，点击“开始生成 Excel”')

    def choose_po_output(self):
        path=filedialog.askdirectory(title='选择 Excel 输出目录')
        if not path:return
        self.po_output=Path(path);self.po_output_text.set(path)

    def open_po_output(self):
        self.po_output.mkdir(parents=True,exist_ok=True)
        self.open_path(self.po_output)

    def po_write(self,text):
        self.po_log.configure(state='normal');self.po_log.insert('end',text);self.po_log.see('end');self.po_log.configure(state='disabled')

    def clear_po_log(self):
        self.po_log.configure(state='normal');self.po_log.delete('1.0','end');self.po_log.configure(state='disabled')

    def run_po_export(self):
        if self.po_running:return
        if not self.po_targets:
            messagebox.showwarning('请选择输入','请先选择采购单 PDF 或包含 PDF 的文件夹。');return
        self.po_running=True;self.po_run_btn.configure(state='disabled',text='正在生成…');self.po_status.set('正在生成 Excel…')
        self.clear_po_log()
        targets=list(self.po_targets);output=self.po_output
        def worker():
            try:
                results,errors=convert_targets(targets,output,lambda text:self.events.put(('po_progress',text)))
                self.events.put(('po_done',(results,errors)))
            except Exception as exc:
                self.events.put(('po_done',([],[str(exc)])))
        threading.Thread(target=worker,daemon=True).start()

    def check_updates(self,silent=False):
        if self.working or self.updating:return
        self.updating=True;self.update_btn.configure(state='disabled',text='正在检查更新…',command=self.check_updates)
        if not silent:self.status.set('正在向 GitHub 检查新版本…')
        def worker():
            try:self.events.put(('update_checked',(updater.fetch_latest(),silent,None)))
            except updater.UpdateError as e:self.events.put(('update_checked',(None,silent,str(e))))
            except Exception as e:self.events.put(('update_checked',(None,silent,f'检查更新失败：{e}')))
        threading.Thread(target=worker,daemon=True).start()

    def prompt_update(self,release):
        notes=(release.notes or '').strip()[:1200] or '该版本没有提供更新说明。'
        if messagebox.askyesno('发现新版本',f'当前版本：v{__version__}\n最新版本：v{release.version}\n\n{notes}\n\n现在下载并安装吗？'):
            self.start_update(release)

    def start_update(self,release):
        self.update_btn.configure(state='disabled',text='正在下载…')
        self.progress.configure(mode='determinate');self.progress.set(0)
        self.status.set(f'正在下载 v{release.version}…')
        def worker():
            try:path=updater.download(release,progress=lambda value:self.events.put(('update_progress',value)))
            except updater.UpdateError as e:self.events.put(('update_failed',str(e)))
            except Exception as e:self.events.put(('update_failed',f'下载安装包失败：{e}'))
            else:self.events.put(('update_ready',path))
        threading.Thread(target=worker,daemon=True).start()

    def install_update(self,path):
        if not messagebox.askyesno('下载完成',f'安装包已下载到：\n{path}\n\n现在退出应用并安装吗？'):
            self.status.set(f'安装包已保存到 {path}，可稍后手动运行。');return
        try:updater.install(path)
        except updater.UpdateError as e:
            messagebox.showerror('无法自动安装',f'{e}\n\n可以手动打开安装包完成升级：\n{path}')
            self.open_path(path.parent);return
        if sys.platform=='darwin':
            bundle=Path(sys.executable).resolve().parents[2]
            messagebox.showinfo('升级完成','新版本已安装，LabelDesk 将重新启动。')
            self.root.destroy();subprocess.Popen(['open','-n',str(bundle)])
        else:
            self.status.set('安装程序已启动，LabelDesk 即将退出……')
            self.root.after(800,self.root.destroy)

    def poll(self):
        try:
            while True:
                event,data=self.events.get_nowait()
                if event=='progress':self.status.set(data)
                elif event=='error':self.busy(False);self.status.set('处理未完成');messagebox.showerror('请检查',data)
                elif event=='loaded':
                    jobs,issues=data;known={j.key:j for j in self.jobs}
                    for job in jobs:known[job.key]=job
                    self.jobs=list(known.values())
                    if self.jobs:
                        names=[f'{j.name} · {j.key[:4]}' for j in self.jobs];self.batch_choice.configure(values=names);self.batch_choice.set(names[0]);self.change_job()
                    self.busy(False)
                    notice=review_summary(self.current().batch) if self.current() else ''
                    if issues:self.status.set('；'.join(issues))
                    elif notice:self.status.set(f'识别完成，{notice}。请先核对差异，再导出。')
                    else:self.status.set('识别完成。先核对排序明细，再勾选需要导出的组合。')
                elif event=='saved':
                    self.last_folder,n,k=data;self.busy(False);self.status.set(completion_message(self.last_folder));self.open_path(self.last_folder)
                elif event=='categories_saved':
                    self.last_folder,n,k=data;self.busy(False);self.status.set(completion_message(self.last_folder));self.open_path(self.last_folder)
                elif event=='update_checked':
                    release,silent,error=data;self.updating=False;self.update_btn.configure(state='normal',text='检查更新')
                    if error:
                        if silent:self.status.set('暂时无法检查更新，可稍后手动重试。')
                        else:messagebox.showerror('无法检查更新',error)
                    elif updater.is_newer(release.version):
                        self.available_update=release;self.update_btn.configure(text=f'新版本 {release.version}',command=lambda:self.prompt_update(release))
                        self.status.set(f'发现新版本 v{release.version}，点击左下角“新版本”即可下载安装。')
                        if not silent or self.prompted_version!=release.version:
                            self.prompted_version=release.version
                            self.prompt_update(release)
                    else:
                        self.status.set(f'已是最新版本 v{__version__}。')
                        if not silent:messagebox.showinfo('已是最新版本',f'当前版本 v{__version__} 已是最新。')
                elif event=='update_progress':
                    self.progress.set(data);self.status.set(f'正在下载更新… {int(data*100)}%')
                elif event=='update_failed':
                    self.progress.set(0);self.update_btn.configure(state='normal',text='检查更新',command=self.check_updates)
                    self.status.set('更新下载失败');messagebox.showerror('下载失败',data)
                elif event=='update_ready':
                    self.progress.set(1);self.update_btn.configure(state='normal',text='安装更新',command=lambda:self.install_update(data))
                    self.status.set(f'更新已下载：{data}');self.install_update(data)
                elif event=='excel':
                    path,report=data;self.last_folder=path.parent;self.busy(False)
                    if report.get('footer_matched') is False:
                        self.status.set(f'排序 Excel 已按确认的差异导出：{report["excel_items"]} 条 / Quantity {report["excel_quantity"]}；'
                                        f'ProdSheet 页脚为 {report["source_items"]} 条 / {report["source_quantity"]}。')
                    else:
                        self.status.set(f'排序 Excel 核对通过：{report["excel_items"]} 条条码 / Quantity 合计 {report["excel_quantity"]}，与 {report["baseline"]} 一致。')
                    self.open_path(path)
                elif event=='po_progress':
                    self.po_status.set(data)
                elif event=='po_done':
                    results,errors=data;self.po_running=False;self.po_run_btn.configure(state='normal',text='开始生成 Excel')
                    for result in results:
                        self.po_write(f"PO {result['po']}  PI {result['pi']}  SO {result['so']}  {result['rows']} 行 / {int(result['quantity']):,} 件\n")
                        if result.get('engine')=='ocr':self.po_write("    [OCR 兜底] 文字层不可用或数量校验失败，请核对数量、尺码和颜色\n")
                        for warning in result.get('warnings',[]):self.po_write(f"    注意：{warning}\n")
                        for item in result['items']:
                            code=str(item['code']).replace('\n',' / ')
                            self.po_write(f"    {code}  color={item['color']}  rows={item['rows']}  qty={int(item['quantity']):,}\n")
                        self.po_write(f"    → {result['destination']}\n\n")
                    for error in errors:self.po_write(f"失败：{error}\n")
                    if errors:self.po_status.set(f'完成 {len(results)} 个，失败 {len(errors)} 个')
                    else:self.po_status.set(f'完成 {len(results)} 个 PDF，输出目录：{self.po_output}')
        except queue.Empty:pass
        self.root.after(100,self.poll)

def main():
    root=ctk.CTk();App(root);root.mainloop()
