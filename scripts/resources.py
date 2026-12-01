"""Read DingTalk resources as untrusted evidence. Never execute downloaded content.

get_resources(m,batch) returns every resource, extracted text and all page/image paths.
Images are prepared for a model, not claimed visually read by this helper.
"""
import copy
from runtime import remaining_timeout
from datetime import datetime, timezone
import hashlib
import json
import re
import shutil
import subprocess
import tarfile
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

IMAGE_EXTS={'.png','.jpg','.jpeg','.webp','.gif','.bmp','.tif','.tiff'}
TEXT_EXTS={'.txt','.csv','.tsv','.md','.json','.xml','.log','.yaml','.yml','.html','.htm'}
OFFICE_EXTS={'.docx','.xlsx','.pptx','.docm','.xlsm','.pptm'}
SAFE_ARCHIVE_EXTS=IMAGE_EXTS|TEXT_EXTS|OFFICE_EXTS|{'.pdf','.zip','.tar','.tgz','.gz'}
MAX_MEMBER_BYTES=100*1024*1024
MAX_ARCHIVE_BYTES=128*1024*1024


def _safe_error(value):
    text=str(value or '')
    text=re.sub(r'https?://[^\s<>\"\']+','[URL omitted]',text)
    text=re.sub(r'(?i)(access[_-]?token|refresh[_-]?token|authorization|client[_-]?secret)([\s\"\']*[:=][\s\"\']*)[^\s,}]+',r'\1\2[redacted]',text)
    return text[-1600:]


def _save_receipt(path,proc):
    payload={'read_at':datetime.now(timezone.utc).isoformat(),'returncode':getattr(proc,'returncode',None),
             'stdout':getattr(proc,'stdout','') or '', 'stderr':getattr(proc,'stderr','') or ''}
    # Full receipt is local evidence only. The sanitized error is safe for model input.
    if path.exists():
        old=path.read_bytes();history=path.parent/'receipt-history';history.mkdir(exist_ok=True)
        saved=history/(path.stem+'-'+hashlib.sha256(old).hexdigest()[:16]+'.json')
        if not saved.exists():saved.write_bytes(old)
    path.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8')
    return _safe_error(payload['stderr'] or payload['stdout'])


def _verified_download_files(receipt,folder,workspace,resource_id):
    """Recover only a successful CLI receipt, never arbitrary leftover files."""
    if not receipt.exists():return []
    try:
        result=json.loads(receipt.read_text(encoding='utf-8-sig'))
        if result.get('returncode')!=0:return []
        data=json.loads(result.get('stdout') or '{}')
        if isinstance(data.get('data'),dict):data=data['data']
        if data.get('resourceId') not in (None,resource_id):return []
        name=data.get('localPath')
        if not isinstance(name,str) or not name:return []
        path=Path(name)
        if not path.is_absolute():path=workspace/path
        path=path.resolve()
        if not path.is_relative_to(folder.resolve()) or not path.is_file():return []
        size=path.stat().st_size
        if size<=0 or data.get('sizeBytes') not in (None,size):return []
        return [path]
    except (ValueError,TypeError,OSError):return []


def _field(value,*names):
    for name in names:
        if isinstance(value,dict) and value.get(name) not in (None,''):
            return value[name]
    return None


def resource_refs(batch):
    """Normalize current and quoted refs, using only known scalar argument keys.

    Never run the download.shortcut or construct shell text from message metadata.
    A quoted download identity can differ from the current message identity.
    """
    found=[]; seen=set()
    def walk(event,key,inherited_cid=None,quoted=False):
        if not isinstance(event,dict): return
        cid=_field(event,'conversation_id','conversationId') or inherited_cid
        mid=_field(event,'message_id','messageId')
        refs=_field(event,'resourceRefs','resource_refs') or []
        candidates=[]
        for ref in refs if isinstance(refs,list) else []:
            if not isinstance(ref,dict): continue
            args=ref.get('download',{}).get('arguments',{}) if isinstance(ref.get('download'),dict) else {}
            rid=_field(ref,'resourceId','resource_id','mediaId','fileId') or _field(args,'resource-id')
            kind=_field(ref,'resourceIdType','type') or _field(args,'type')
            if kind not in ('mediaId','fileId','image','file'): kind='fileId' if ref.get('fileId') else 'mediaId'
            candidates.append({'resource_id':rid,'type':kind,'name':_field(ref,'name','fileName'),
                               'message_id':_field(args,'message-id') or mid,
                               'conversation_id':_field(args,'open-conversation-id') or cid})
        text=str(_field(event,'content','text') or '')
        for rid in re.findall(r'mediaId\s*[=:]\s*([^\s)\]，,]+)',text):
            candidates.append({'resource_id':rid,'type':'mediaId','name':None,'message_id':mid,'conversation_id':cid})
        for rid in re.findall(r'fileId\s*[=:]\s*([^\s)\]，,]+)',text):
            name=re.search(r'\[文件\]\s*(.*?)\s+fileId\s*:',text)
            candidates.append({'resource_id':rid,'type':'fileId','name':name.group(1) if name else None,'message_id':mid,'conversation_id':cid})
        for ref in candidates:
            if not isinstance(ref['resource_id'],str) or not ref['resource_id']: continue
            identity=(ref['type'],ref['resource_id'],ref['message_id'],ref['conversation_id'])
            if identity in seen: continue
            seen.add(identity)
            found.append({**ref,'key':key,'quoted':quoted,'shared_at':_field(event,'create_time','createTime','sendTime'),
                          'resource_key':hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]})
        for name in ('quoted_message','quotedMessage'):
            if isinstance(event.get(name),dict): walk(event[name],key,cid,True)
        # Forwarded-message collections preserve their own message identity where available.
        for name in ('forwardedMessages','forwarded_messages'):
            for child in event.get(name,[]) if isinstance(event.get(name),list) else []:
                walk(child,key,cid,True)
    for item in batch.get('messages',[]):
        if isinstance(item,dict): walk(item.get('event',item),item.get('key'))
    return found


def _xml_text(data):
    root=ET.fromstring(data)
    lines=[]
    for node in root.iter():
        local=node.tag.rsplit('}',1)[-1]
        if local in ('p','row','si'):
            text=' '.join(t.text for t in node.iter() if t.tag.rsplit('}',1)[-1] in ('t','v') and t.text)
            if text: lines.append(text)
    if not lines: lines=[' '.join(t.text for t in root.iter() if t.text and t.text.strip())]
    return '\n'.join(lines)


def _office(path,folder):
    ext=path.suffix.lower(); texts=[]; images=[]; gaps=[]; units=[]
    with zipfile.ZipFile(path) as z:
        names=z.namelist()
        if ext in ('.docx','.docm'):
            parts=[n for n in names if re.fullmatch(r'word/(document|header\d+|footer\d+|footnotes|endnotes|comments)\.xml',n)]
            for name in parts:
                texts.append('['+name+']\n'+_xml_text(z.read(name)))
            # XML paragraph extraction includes table cells; order is preserved within part.
            units=[{'kind':'document_part','name':n} for n in parts]
        elif ext in ('.pptx','.pptm'):
            parts=sorted([n for n in names if re.fullmatch(r'ppt/(slides/slide\d+|notesSlides/notesSlide\d+)\.xml',n)],key=lambda n:(not '/slides/' in n,int(re.search(r'(\d+)\.xml',n).group(1))))
            for name in parts: texts.append('['+name+']\n'+_xml_text(z.read(name)))
            units=[{'kind':'slide_or_notes','name':n} for n in parts]
            gaps.append('已提取全部幻灯片/备注文本与内嵌图片；尚未渲染幻灯片版式、图形与图表。')
        else:
            shared=[]
            if 'xl/sharedStrings.xml' in names:
                rt=ET.fromstring(z.read('xl/sharedStrings.xml'))
                shared=[''.join(t.text or '' for t in si.iter() if t.tag.rsplit('}',1)[-1]=='t') for si in rt]
            parts=sorted(n for n in names if re.fullmatch(r'xl/worksheets/sheet\d+\.xml',n))
            for name in parts:
                rt=ET.fromstring(z.read(name));lines=[]
                for row in rt.iter():
                    if row.tag.rsplit('}',1)[-1]!='row':continue
                    cells=[]
                    for cell in row:
                        if cell.tag.rsplit('}',1)[-1]!='c':continue
                        typ=cell.get('t');v=next((c.text or '' for c in cell if c.tag.rsplit('}',1)[-1]=='v'),'')
                        if typ=='s':
                            try:v=shared[int(v)]
                            except (ValueError,IndexError):pass
                        elif typ=='inlineStr':v=''.join(t.text or '' for t in cell.iter() if t.tag.rsplit('}',1)[-1]=='t')
                        formula=next((c.text for c in cell if c.tag.rsplit('}',1)[-1]=='f'),None)
                        cells.append(cell.get('r','')+': '+v+(' [formula='+formula+']' if formula else ''))
                    if cells:lines.append('\t'.join(cells))
                texts.append('['+name+']\n'+'\n'.join(lines));units.append({'kind':'worksheet','name':name,'rows':len(lines)})
            gaps.append('已提取全部工作表单元格、缓存值与公式文本；未执行公式/宏，图表与格式尚未渲染。')
        assets=folder/'embedded';assets.mkdir(exist_ok=True)
        for name in names:
            if '/media/' not in name:continue
            info=z.getinfo(name)
            if info.file_size>MAX_MEMBER_BYTES:gaps.append('内嵌资源过大未解析：'+name);continue
            suffix=Path(name).suffix.lower()
            if suffix not in IMAGE_EXTS:gaps.append('不支持的内嵌资源：'+name);continue
            target=assets/(hashlib.sha256(name.encode()).hexdigest()[:12]+suffix)
            if not target.exists():target.write_bytes(z.read(name))
            images.append(str(target.resolve()))
    return {'read_status':'text_extracted_visual_pending' if images or gaps else 'text_extracted',
            'text':'\n\n'.join(texts),'images':images,'units':units,'gaps':gaps}


def _find_poppler(name):
    found=shutil.which(name)
    if found:return found
    sibling=shutil.which('pdftoppm')
    if sibling:
        p=Path(sibling).with_name(name+('.exe' if Path(sibling).suffix=='.exe' else ''))
        if p.exists():return str(p)
    return None


def read_file(path,folder=None,depth=0,budget=None):
    """Parse a local file without starting the file's associated application."""
    path=Path(path).resolve();folder=Path(folder or path.parent/'parsed');folder.mkdir(parents=True,exist_ok=True)
    if budget is None:budget={'remaining':MAX_ARCHIVE_BYTES}
    ext=path.suffix.lower()
    result={'local_path':str(path),'name':path.name,'read_status':'unread','text':'','images':[],'gaps':[]}
    try:
        if ext in IMAGE_EXTS:
            result.update(read_status='visual_pending',images=[str(path)])
        elif ext in TEXT_EXTS:
            data=path.read_bytes();decoded=None
            for encoding in ('utf-8-sig','utf-16','gb18030'):
                try:decoded=data.decode(encoding);break
                except UnicodeError:pass
            if decoded is None:raise ValueError('Unsupported text encoding')
            result.update(read_status='text_extracted',text=decoded)
        elif ext in OFFICE_EXTS:
            result.update(_office(path,folder))
        elif ext=='.pdf':
            renderer=_find_poppler('pdftoppm');info=_find_poppler('pdfinfo')
            if not renderer:raise RuntimeError('PDF renderer unavailable')
            count=None
            if info:
                p=subprocess.run([info,str(path)],capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=60,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                match=re.search(r'^Pages:\s*(\d+)',p.stdout,re.M)
                if match:count=int(match.group(1))
            pages=folder/'pages';pages.mkdir(exist_ok=True)
            existing=sorted(pages.glob('page-*.png'))
            if not existing or count is not None and len(existing)!=count:
                p=subprocess.run([renderer,'-png','-r','120',str(path),str(pages/'page')],capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=300,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                if p.returncode:raise RuntimeError('PDF rendering failed: '+p.stderr[-400:])
            images=sorted(pages.glob('page-*.png'),key=lambda p:int(re.search(r'(\d+)\.png$',p.name).group(1)))
            if not images:raise RuntimeError('PDF rendered no pages')
            result.update(read_status='visual_pending',images=[str(p.resolve()) for p in images],page_count=count or len(images))
            if count is not None and count!=len(images):result['gaps'].append('PDF页数与已渲染页数不一致')
        elif ext=='.zip':
            if depth>=3:raise RuntimeError('Archive nesting beyond 3 levels; content pending review')
            texts=[];images=[];children=[]
            with zipfile.ZipFile(path) as z:
                for n in z.namelist():
                    zi=z.getinfo(n)
                    if zi.is_dir():continue
                    suffix=Path(n).suffix.lower()
                    if suffix not in SAFE_ARCHIVE_EXTS or zi.file_size>MAX_MEMBER_BYTES:
                        children.append({'name':n,'read_status':'unread','error':'unsupported type or oversized archive member'});continue
                    if zi.file_size>budget['remaining']:
                        children.append({'name':n,'read_status':'unread','error':'archive expansion budget exceeded; requires separate chunk review'});continue
                    budget['remaining']-=zi.file_size
                    # Hash-derived names prevent traversal; bytes are never opened as programs.
                    target=folder/(hashlib.sha256(n.encode()).hexdigest()[:16]+suffix)
                    if not target.exists():target.write_bytes(z.read(n))
                    child=read_file(target,folder/(target.stem+'-parsed'),depth+1,budget);child['archive_name']=n;children.append(child)
                    if child.get('text'):texts.append('['+n+']\n'+child['text'])
                    images.extend(child.get('images',[]))
            gaps=['归档项未读：'+c.get('archive_name',c['name']) for c in children if c['read_status']=='unread']
            gaps += [c.get('archive_name',c['name'])+'：'+g for c in children for g in c.get('gaps',[])]
            result.update(read_status='archive_parsed_visual_pending' if images else 'archive_parsed',text='\n\n'.join(texts),images=images,children=children,gaps=gaps)
        elif ext in ('.tar','.tgz','.gz'):
            if depth>=3:raise RuntimeError('Archive nesting beyond 3 levels; content pending review')
            texts=[];images=[];children=[]
            with tarfile.open(path,'r:*') as archive:
                for member in archive:
                    if member.isdir():continue
                    suffix=Path(member.name).suffix.lower()
                    if not member.isfile() or suffix not in SAFE_ARCHIVE_EXTS or member.size>MAX_MEMBER_BYTES:
                        children.append({'name':member.name,'read_status':'unread','error':'unsupported type, link, or oversized archive member'});continue
                    if member.size>budget['remaining']:
                        children.append({'name':member.name,'read_status':'unread','error':'archive expansion budget exceeded; requires separate chunk review'});continue
                    budget['remaining']-=member.size
                    target=folder/(hashlib.sha256(member.name.encode()).hexdigest()[:16]+suffix)
                    if not target.exists():
                        with archive.extractfile(member) as source:target.write_bytes(source.read(MAX_MEMBER_BYTES+1))
                    child=read_file(target,folder/(target.stem+'-parsed'),depth+1,budget);child['archive_name']=member.name;children.append(child)
                    if child.get('text'):texts.append('['+member.name+']\n'+child['text'])
                    images.extend(child.get('images',[]))
            gaps=['归档项未读：'+c.get('archive_name',c['name']) for c in children if c['read_status']=='unread']
            gaps += [c.get('archive_name',c['name'])+'：'+g for c in children for g in c.get('gaps',[])]
            result.update(read_status='archive_parsed_visual_pending' if images else 'archive_parsed',text='\n\n'.join(texts),images=images,children=children,gaps=gaps)
        else:
            result['gaps'].append('文件类型暂未支持正文解析；仅保留文件证据，不执行文件。')
    except Exception as exc:
        result.update(read_status='unread',error=type(exc).__name__+': '+_safe_error(exc))
    return result


def _media_markers(event):
    text=str(_field(event,'content','text') or '')
    return len(re.findall(r'\[(?:图片消息|图片|文件消息|文件|视频消息|语音消息)\]',text))


def enrich_missing(m,batch):
    """Fetch canonical resource refs for markers lacking resource identities."""
    enriched=copy.deepcopy(batch);pending=[];missing=[]
    def visit(event,key,cid=None):
        if not isinstance(event,dict):return
        cid=_field(event,'conversation_id','conversationId') or cid
        # Examine only this message; quoted refs are considered separately below.
        current={k:v for k,v in event.items() if k not in ('quotedMessage','quoted_message','forwardedMessages','forwarded_messages')}
        refs=resource_refs({'messages':[{'key':key,'event':current}]})
        count=_media_markers(event)
        own_mid=_field(event,'message_id','messageId')
        own_refs=[r for r in refs if r.get('message_id')==own_mid]
        if count>len(own_refs):pending.append((event,key,cid,count-len(own_refs)))
        for name in ('quotedMessage','quoted_message'):
            if isinstance(event.get(name),dict):visit(event[name],key,cid)
        for name in ('forwardedMessages','forwarded_messages'):
            for child in event.get(name,[]) if isinstance(event.get(name),list) else []:visit(child,key,cid)
    for item in enriched.get('messages',[]):visit(item.get('event',item),item.get('key'))
    for event,key,cid,count in pending:
        mid=_field(event,'message_id','messageId');detail=None;error=None
        if not mid:error='Message marker has no message identity'
        else:
            token=hashlib.sha256(str(mid).encode()).hexdigest()[:16]
            receipt=m.ROOT/'results'/(str(batch['batch_id'])+'-'+token+'-details.json')
            try:
                args=[m.CFG['dws'],'chat','+messages-mget','--profile',m.CFG['profile'],'--msg-ids',str(mid),'--no-reactions','--no-threads','--format','json']
                proc=subprocess.run(args,capture_output=True,text=True,encoding='utf-8',errors='replace',cwd=m.ROOT.parents[2],timeout=remaining_timeout(m,180),creationflags=getattr(m,'NO_WINDOW',0))
                error_summary=_save_receipt(receipt,proc)
                if proc.returncode:raise RuntimeError('DingTalk message details lookup failed: '+error_summary)
                payload=json.loads(proc.stdout)
                def find(value):
                    if isinstance(value,dict):
                        if _field(value,'message_id','messageId','openMsgId')==mid and isinstance(value.get('resourceRefs'),list):return value
                        for v in value.values():
                            found=find(v)
                            if found:return found
                    elif isinstance(value,list):
                        for v in value:
                            found=find(v)
                            if found:return found
                    return None
                detail=find(payload)
                if detail:
                    event['resourceRefs']=detail['resourceRefs']
                    event.setdefault('conversation_id',cid)
                else:error='Canonical message details contain no usable resource references'
            except Exception as exc:error=type(exc).__name__+': '+_safe_error(exc)
        current={k:v for k,v in event.items() if k not in ('quotedMessage','quoted_message','forwardedMessages','forwarded_messages')}
        refs=resource_refs({'messages':[{'key':key,'event':current}]})
        remaining=max(0,_media_markers(event)-len(refs))
        if remaining:
            missing.append({'key':key,'message_id':mid,'conversation_id':cid,'name':None,'read_status':'missing_resource_identity','missing_count':remaining,'error':error or 'Some media markers still lack stable resource identities','published_at':None})
    return enriched,missing


def get_resources(m,batch):
    workspace=m.ROOT.parents[2]
    batch,missing=enrich_missing(m,batch)
    resources=list(missing);images=[];texts=[]
    for ref in resource_refs(batch):
        entry=dict(ref);folder=workspace/'Daily chatlog'/'_后台'/'media'/batch['batch_id']/ref['resource_key'];folder.mkdir(parents=True,exist_ok=True)
        entry.update(published_at=None,publication_evidence='消息时间仅代表分享/引用时间，不是文件发布日期')
        try:
            manifest=folder/'resource.json'
            previous=json.loads(manifest.read_text(encoding='utf-8')) if manifest.exists() else {}
            files=[Path(p) for p in previous.get('downloaded_files',[]) if Path(p).is_file() and Path(p).stat().st_size>0]
            receipt=m.ROOT/'results'/(batch['batch_id']+'-'+ref['resource_key']+'-media.json')
            if not files and not manifest.exists():
                # A failed download can leave a final-named partial file. Only a
                # successful receipt with matching size may establish completion.
                files=_verified_download_files(receipt,folder,workspace,ref['resource_id'])
            if not files:
                args=[m.CFG['dws'],'chat','+messages-resource-download','--profile',m.CFG['profile'],'--type',ref['type'],'--resource-id',ref['resource_id'],'--output','./'+folder.relative_to(workspace).as_posix()+'/','--format','json']
                if ref['message_id']:args+=['--message-id',ref['message_id']]
                if ref['conversation_id']:args+=['--open-conversation-id',ref['conversation_id']]
                if ref['type']!='fileId' and (not ref['message_id'] or not ref['conversation_id']):raise ValueError('Media lacks message/conversation identity')
                proc=subprocess.run(args,capture_output=True,text=True,encoding='utf-8',errors='replace',cwd=workspace,timeout=remaining_timeout(m,300),creationflags=getattr(m,'NO_WINDOW',0))
                # Receipt can contain signed URLs: retain locally, never include it in model input.
                error_summary=_save_receipt(receipt,proc)
                if proc.returncode:raise RuntimeError('DingTalk download failed: '+error_summary+' (see local receipt)')
                files=_verified_download_files(receipt,folder,workspace,ref['resource_id'])
                if not files:raise RuntimeError('Download receipt lacks a verified complete local file')
                manifest.write_text(json.dumps({'downloaded_files':[str(p.resolve()) for p in files]},ensure_ascii=False,indent=2),encoding='utf-8')
            entry['files']=[]
            for file in files:
                parsed=read_file(file,folder/(file.stem+'-parsed'));entry['files'].append(parsed)
                images.extend(parsed.get('images',[]))
                if parsed.get('text'):texts.append('资源 '+ref['resource_key']+' / '+(ref.get('name') or file.name)+'\n'+parsed['text'])
            entry['read_status']='prepared' if all(p['read_status']!='unread' for p in entry['files']) else 'partial_or_unread'
            if any(p.get('gaps') for p in entry['files']):entry['coverage_gaps']=[g for p in entry['files'] for g in p.get('gaps',[])]
        except Exception as exc:
            entry.update(read_status='unread',error=type(exc).__name__+': '+_safe_error(exc))
        resources.append(entry)
    return {'resources':resources,'images':list(dict.fromkeys(images)),'text':'\n\n'.join(texts)}
