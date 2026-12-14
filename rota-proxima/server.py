#!/usr/bin/env python3
import gzip, io, json, math, mimetypes, os, re, urllib.parse, urllib.request, time, threading, base64, uuid
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import requests
import routing
from requests.adapters import HTTPAdapter

BASE_DIR=Path(__file__).resolve().parent
STATIC_DIR=BASE_DIR/'static'
HOST=os.environ.get('ROTA_HOST','0.0.0.0')
# Render define PORT automaticamente (padrao 10000). Localmente continua 8080.
PORT=int(os.environ.get('PORT') or os.environ.get('ROTA_PORT','8080'))
IS_RENDER=os.environ.get('RENDER','').strip().lower()=='true'
IS_VERCEL=os.environ.get('VERCEL','')=='1'
FORCE_SECURE_COOKIES=IS_RENDER or IS_VERCEL or os.environ.get('FORCE_SECURE_COOKIES','').strip().lower() in ('1','true','yes','on')
SUPABASE_URL=os.environ.get('SUPABASE_URL','https://uufkwqdsixvuhiyoyyyy.supabase.co').rstrip('/')
SUPABASE_KEY=os.environ.get('SUPABASE_PUBLISHABLE_KEY','').strip()
REST=f'{SUPABASE_URL}/rest/v1'
AUTH=f'{SUPABASE_URL}/auth/v1'
ADMIN_FN=f'{SUPABASE_URL}/functions/v1/rota-admin'
USER_AGENT='RotaProxima/3.0'
SUPABASE_HTTP_TIMEOUT=(5,30)
SUPABASE_UNAVAILABLE_MESSAGE='O serviço de dados está temporariamente indisponível. Tente novamente em alguns instantes.'
AUTH_REFRESH_UNAVAILABLE_MESSAGE='Não foi possível renovar sua sessão agora. Tente novamente em alguns instantes.'
PRIORITY_FACTOR={'urgent':.55,'high':.78,'normal':1.0,'low':1.18}
SERVICE_TYPE_LABEL={'collection':'Coleta','delivery':'Entrega'}
VALID_SERVICE_TYPES=frozenset(SERVICE_TYPE_LABEL)
BUILD_ID='SERVICE-TYPE-INTEGRITY-2026-09-02'

HTTP=requests.Session()
HTTP.mount('https://', HTTPAdapter(pool_connections=20, pool_maxsize=40, max_retries=1))
HTTP.mount('http://', HTTPAdapter(pool_connections=10, pool_maxsize=20, max_retries=1))
_AUTH_CACHE={}
_AUTH_CACHE_LOCK=threading.Lock()
_AUTH_CACHE_TTL=120
_AUTH_FETCH_LOCK=threading.Lock()
_AUTH_REFRESH_LOCK=threading.Lock()
_REFRESH_RESULT_CACHE={}
_REFRESH_RESULT_TTL=15
_CEP_CACHE={}
_CEP_CACHE_LOCK=threading.Lock()
_CEP_CACHE_TTL=86400
_GEO_CACHE={}
_GEO_CACHE_LOCK=threading.Lock()
_GEO_CACHE_TTL=604800
_NOMINATIM_LOCK=threading.Lock()
_NOMINATIM_LAST=0.0
_STATIC_ASSET_CACHE={}
_STATIC_ASSET_CACHE_LOCK=threading.Lock()
_USER_PRESENCE={}
_USER_LAST_ACTIVITY={}
_USER_PRESENCE_LOCK=threading.Lock()
_USER_PRESENCE_TTL=90


def now_iso(): return datetime.now(timezone.utc).isoformat(timespec='seconds')
def mark_user_presence(user_id,device_id,now=None,seen_at=None):
    if not user_id or not device_id:return False
    current=time.monotonic() if now is None else float(now)
    activity=now_iso() if seen_at is None else str(seen_at)
    with _USER_PRESENCE_LOCK:
        devices=_USER_PRESENCE.setdefault(str(user_id),{})
        expired=[key for key,expires_at in devices.items() if expires_at<=current]
        for key in expired:devices.pop(key,None)
        devices[str(device_id)]=current+_USER_PRESENCE_TTL
        _USER_LAST_ACTIVITY[str(user_id)]=activity
    return True
def clear_device_presence(device_id):
    if not device_id:return False
    removed=False
    with _USER_PRESENCE_LOCK:
        for user_id,devices in list(_USER_PRESENCE.items()):
            if str(device_id) in devices:
                devices.pop(str(device_id),None);removed=True
            if not devices:_USER_PRESENCE.pop(user_id,None)
    return removed
def user_is_online(user_id,now=None):
    if not user_id:return False
    current=time.monotonic() if now is None else float(now)
    with _USER_PRESENCE_LOCK:
        devices=_USER_PRESENCE.get(str(user_id),{})
        expired=[key for key,expires_at in devices.items() if expires_at<=current]
        for key in expired:devices.pop(key,None)
        if not devices:_USER_PRESENCE.pop(str(user_id),None)
        return bool(devices)
def user_last_activity(user_id):
    if not user_id:return None
    with _USER_PRESENCE_LOCK:return _USER_LAST_ACTIVITY.get(str(user_id))
def stateless_post(url,**kwargs):
    """POST sem cookie jar compartilhado entre requisições de aparelhos distintos."""
    return requests.post(url,**kwargs)
def clean_cep(v): return ''.join(c for c in str(v or '') if c.isdigit())
def hms(v): return str(v or '')[:5]
def num(v):
    try: return float(v) if v not in ('',None) else None
    except: return None
def validated_service_type(value,default='collection'):
    service_type=str(value or default).strip().lower()
    if service_type not in VALID_SERVICE_TYPES:raise ValueError('Tipo de atendimento inválido')
    return service_type

def fetch_json(url,timeout=15,headers=None):
    # Reaproveita conexões TCP/TLS para serviços externos (CEP, mapa e OSRM).
    r=HTTP.get(url,headers={'User-Agent':USER_AGENT,**(headers or {})},timeout=timeout)
    r.raise_for_status()
    return r.json()

def viacep_lookup(cep):
    c=clean_cep(cep)
    if len(c)!=8: raise ValueError('CEP deve ter 8 dígitos')
    now=time.monotonic()
    with _CEP_CACHE_LOCK:
        cached=_CEP_CACHE.get(c)
        if cached and cached[0] > now:
            return dict(cached[1])
    d=fetch_json(f'https://viacep.com.br/ws/{c}/json/', timeout=8)
    if d.get('erro'): raise ValueError('CEP não encontrado')
    result={'cep':d.get('cep',''),'street':d.get('logradouro',''),'district':d.get('bairro',''),'city':d.get('localidade',''),'state':d.get('uf','')}
    with _CEP_CACHE_LOCK:
        _CEP_CACHE[c]=(now+_CEP_CACHE_TTL,dict(result))
        if len(_CEP_CACHE)>1000:
            expired=[k for k,v in _CEP_CACHE.items() if v[0] <= now]
            for k in expired:_CEP_CACHE.pop(k,None)
    return result

def _nominatim_search(q):
    # O serviço público pede baixa frequência. Serializamos chamadas para evitar
    # bloqueios/rate-limit quando uma rota possui vários PEVs ainda sem coordenadas.
    global _NOMINATIM_LAST
    with _NOMINATIM_LOCK:
        wait=1.05-(time.monotonic()-_NOMINATIM_LAST)
        if wait>0: time.sleep(wait)
        try:
            url='https://nominatim.openstreetmap.org/search?'+urllib.parse.urlencode({'q':q,'format':'jsonv2','limit':1,'countrycodes':'br'})
            d=fetch_json(url,timeout=8)
        finally:
            _NOMINATIM_LAST=time.monotonic()
    if d:return float(d[0]['lat']),float(d[0]['lon'])
    return None

def _brasilapi_cep_coords(cep):
    c=clean_cep(cep)
    if len(c)!=8:return None
    try:
        d=fetch_json(f'https://brasilapi.com.br/api/cep/v2/{c}',timeout=6)
        loc=(d or {}).get('location') or {};coords=loc.get('coordinates') or {}
        lat=num(coords.get('latitude'));lng=num(coords.get('longitude'))
        if lat is not None and lng is not None:return lat,lng
    except Exception:pass
    return None

def geocode_address_detailed(addr):
    key='|'.join(str(addr.get(k,'') or '').strip().lower() for k in ('street','number','district','city','state','cep'))
    now=time.monotonic()
    with _GEO_CACHE_LOCK:
        cached=_GEO_CACHE.get(key)
        if cached and cached[0]>now:return cached[1]
    precise=', '.join(x for x in [f"{addr.get('street','')} {addr.get('number','')}".strip(),addr.get('district',''),addr.get('city',''),addr.get('state',''),clean_cep(addr.get('cep','')),'Brasil'] if x)
    generic=', '.join(x for x in [addr.get('street',''),addr.get('district',''),addr.get('city',''),addr.get('state',''),clean_cep(addr.get('cep','')),'Brasil'] if x)
    result=None;source=None;confirmed=False
    try:
        result=_nominatim_search(precise)
        if result is not None: source='nominatim_address'; confirmed=False
    except Exception: result=None
    if result is None and generic!=precise:
        try:
            result=_nominatim_search(generic)
            if result is not None: source='nominatim_street'; confirmed=False
        except Exception: result=None
    if result is None:
        result=_brasilapi_cep_coords(addr.get('cep'))
        if result is not None: source='brasilapi_cep'; confirmed=False
    if result is None:raise ValueError('Não foi possível localizar o endereço no mapa. Confirme latitude/longitude no cadastro da PEV.')
    payload={'lat':float(result[0]),'lng':float(result[1]),'source':source,'confirmed':confirmed}
    with _GEO_CACHE_LOCK:_GEO_CACHE[key]=(now+_GEO_CACHE_TTL,payload)
    return payload

def geocode_address(addr):
    d=geocode_address_detailed(addr);return d['lat'],d['lng']

def haversine(a,b):
    R=6371000; p=math.pi/180; la1,lo1=a[0]*p,a[1]*p; la2,lo2=b[0]*p,b[1]*p
    x=math.sin((la2-la1)/2)**2+math.cos(la1)*math.cos(la2)*math.sin((lo2-lo1)/2)**2
    return 2*R*math.asin(math.sqrt(x))

def build_fallback_matrix(points):
    d=[[haversine(a,b)*1.25 for b in points] for a in points]
    t=[[x/10 for x in row] for row in d]
    return d,t,'haversine'

def osrm_matrix(points):
    if len(points)>101:raise ValueError('Selecione até 100 PEVs por rota.')
    for lat,lng in points:
        if not math.isfinite(lat) or not math.isfinite(lng) or not (-90<=lat<=90 and -180<=lng<=180):
            raise ValueError('Coordenada inválida. Revise o cadastro do PEV.')
    coords=';'.join(f'{p[1]:.7f},{p[0]:.7f}' for p in points)
    base=os.environ.get('OSRM_URL','https://router.project-osrm.org').rstrip('/')
    try:
        data=fetch_json(f'{base}/table/v1/driving/{coords}?annotations=distance,duration',timeout=25)
    except requests.RequestException as exc:
        raise SupaHTTPError(503,'Serviço de roteamento indisponível',
            'Não foi possível calcular o trajeto pelas ruas. Tente novamente; nenhuma estimativa em linha reta foi aplicada.') from exc
    if data.get('code')!='Ok' or not data.get('distances') or not data.get('durations'):
        raise ValueError('O serviço de vias não encontrou trajetos. Confira as coordenadas dos PEVs.')
    n=len(points)
    dist,dur=data['distances'],data['durations']
    if len(dist)!=n or len(dur)!=n or any(len(row)!=n for row in dist+dur):
        raise ValueError('O serviço de vias retornou uma matriz incompleta.')
    for index,waypoint in enumerate(data.get('sources') or []):
        if float(waypoint.get('distance') or 0)>300:
            raise ValueError(f'Ponto {index}: coordenada a mais de 300 m da via. Confirme a entrada do local no cadastro.')
    return dist,dur,'osrm'

def route_cost(order,dist,priorities,return_origin=False):
    total=0;prev=0;legs=[]
    for i in order:
        x=routing.edge(dist,prev,i);legs.append(x);total+=x;prev=i
    if return_origin and order: total+=routing.edge(dist,prev,0)
    avg=max(1,sum(legs)/len(legs) if legs else 1)
    for pos,i in enumerate(order):
        p=priorities.get(i,'normal')
        if p=='urgent': total+=pos*avg*.42
        elif p=='high': total+=pos*avg*.18
        elif p=='low': total-=pos*avg*.03
    return total

def optimize_order(dist,priorities,return_origin=False,mode='best'):
    remaining=set(range(1,len(dist)));order=[];cur=0
    while remaining:
        nxt=min(remaining,key=lambda i:(dist[cur][i] if dist[cur][i] is not None else 10**12)*PRIORITY_FACTOR.get(priorities.get(i,'normal'),1))
        order.append(nxt);remaining.remove(nxt);cur=nxt
    if mode=='nearest' or len(order)<4:return order
    best=order[:];best_cost=route_cost(best,dist,priorities,return_origin);changed=True;passes=0
    while changed and passes<12:
        changed=False;passes+=1
        for i in range(len(best)-1):
            for j in range(i+2,len(best)+1):
                cand=best[:i]+list(reversed(best[i:j]))+best[j:]
                c=route_cost(cand,dist,priorities,return_origin)
                if c+.5<best_cost:best,best_cost,changed=cand,c,True
    return best

def hhmm_to_minutes(v):
    try:
        h,m=str(v or '')[:5].split(':');h=int(h);m=int(m)
        return h*60+m if 0<=h<24 and 0<=m<60 else None
    except:return None

def optimize_order_with_exact_times(dist,durations,priorities,exact_times,start_minute,mode='best',windows=None,service_minutes=10):
    return routing.optimize(dist,durations,priorities,exact_times,start_minute,windows,service_minutes,mode)


def commercial_agenda_items(token, commercial_id, date_from, date_to):
    """Agenda pela data da rota e pela carteira atual, não pelo solicitante."""
    params = {
        'select': 'id,sequence,status,pickup_address,service_type,exact_time,window_start,window_end,'
                  'pevs!inner(id,name,city,state,commercial_owner_id),'
                  'routes!inner(id,name,route_date,status)',
        'pevs.commercial_owner_id': f'eq.{commercial_id}',
        'routes.and': f'(route_date.gte.{date_from},route_date.lte.{date_to})',
        'routes.status': 'in.(draft,released,in_progress,finished)',
        'order': 'route_id.asc,sequence.asc,id.asc',
        'limit': '500',
    }
    items = []
    offset = 0
    while True:
        rows = Supa.get('route_stops', token, {**params, 'offset': str(offset)}) or []
        for stop in rows:
            pev, route = at_pickup(stop.get('pevs') or {}, stop.get('pickup_address')), stop.get('routes') or {}
            # Defesa adicional: a carteira é sempre definida pelo usuário autenticado.
            if str(pev.get('commercial_owner_id')) != str(commercial_id):
                continue
            if route.get('status') not in ('draft','released','in_progress','finished'):
                continue
            if not date_from <= str(route.get('route_date') or '') <= date_to:
                continue
            items.append({
                'id': stop['id'], 'sequence': stop.get('sequence'),
                'status': stop.get('status'), 'service_type': stop.get('service_type'),
                'exact_time': stop.get('exact_time'),
                'window_start': stop.get('window_start'), 'window_end': stop.get('window_end'),
                'pev_id': pev['id'], 'pev_name': pev.get('name') or 'PEV',
                'city': pev.get('city') or '', 'state': pev.get('state') or '',
                'route_id': route['id'], 'route_name': route.get('name') or 'Rota',
                'route_date': route['route_date'], 'route_status': route['status'],
            })
        if len(rows) < 500:
            break
        offset += len(rows)
    return sorted(items, key=lambda x: (x['route_date'], x['route_id'], x['sequence'] or 0, x['id']))


def collection_report_items(token,date_from,date_to):
    routes=Supa.get('routes',token,{
        'select':'id,name,route_date,status,driver_id,profiles!routes_driver_id_fkey(name)',
        'and':f'(route_date.gte.{date_from},route_date.lte.{date_to})',
        'order':'route_date.desc,id.desc'
    })
    if not routes:return []
    route_map={int(r['id']):r for r in routes};ids=','.join(str(x) for x in route_map)
    stops=[];weighing_rows=[]
    route_ids=list(route_map)
    for start in range(0,len(route_ids),100):
        ids=','.join(str(x) for x in route_ids[start:start+100])
        stops.extend(Supa.get('route_stops',token,{
            'route_id':f'in.({ids})',
            'select':'id,route_id,pev_id,pickup_address,request_id,sequence,status,service_type,exact_time,arrived_at,completed_at,failure_reason,driver_note,collected_weight_kg,pevs(name,street,number,district,city,state,cep,contact_name,phone,commercial_owner_id,profiles!pevs_commercial_owner_id_fkey(id,name)),scheduling_requests(requested_by,profiles!scheduling_requests_requested_by_fkey(name))',
            'order':'route_id.desc,sequence.asc'
        }) or [])
        weighing_rows.extend(Supa.get('route_weighings',token,{'route_id':f'in.({ids})','select':'stop_id,weight_kg'}) or [])
    weight_by_stop={int(w['stop_id']):w.get('weight_kg') for w in weighing_rows if w.get('stop_id') is not None}
    items=[]
    for st in stops:
        st['collected_weight_kg']=weight_by_stop.get(int(st['id']),st.get('collected_weight_kg'))
        r=route_map.get(int(st['route_id'])) or {};drv=r.get('profiles') or {};pev=at_pickup(st.pop('pevs',{}) or {},st.get('pickup_address'));req=st.pop('scheduling_requests',{}) or {};requester=req.get('profiles') or {};owner=pev.pop('profiles',{}) or {}
        items.append({
            **st,'route_name':r.get('name',''),'route_date':r.get('route_date'),'route_status':r.get('status'),
            'driver_id':r.get('driver_id'),'driver_name':drv.get('name',''),
            'pev_name':pev.get('name',''),'street':pev.get('street',''),'number':pev.get('number',''),'district':pev.get('district',''),
            'city':pev.get('city',''),'state':pev.get('state',''),'cep':pev.get('cep',''),'contact_name':pev.get('contact_name',''),'contact_phone':pev.get('phone',''),
            'requested_by_name':requester.get('name',''),'commercial_owner_id':pev.get('commercial_owner_id'),'commercial_owner_name':owner.get('name','')
        })
    return items

def commercial_portfolio_summary(token):
    rows=Supa.get('pevs',token,{'deleted_at':'is.null','active':'eq.true','select':'id,commercial_owner_id,profiles!pevs_commercial_owner_id_fkey(id,name)'})
    out={}
    for row in rows:
        owner=row.get('profiles') or {};oid=str(row.get('commercial_owner_id') or '')
        if not oid:continue
        g=out.setdefault(oid,{'name':owner.get('name') or 'Comercial','pevs':0})
        g['pevs']+=1
    return out

def filter_collection_report(items,status='all',service_type='all',search='',pev='all',route='all',commercial='all'):
    q=(search or '').strip().lower()
    out=[]
    for x in items:
        if status!='all' and x.get('status')!=status:continue
        if service_type!='all' and x.get('service_type','collection')!=service_type:continue
        if pev!='all' and str(x.get('pev_id') or '')!=str(pev):continue
        if route!='all' and str(x.get('route_id') or '')!=str(route):continue
        if commercial!='all' and str(x.get('commercial_owner_id') or '')!=str(commercial):continue
        if q:
            hay=' '.join(str(x.get(k) or '') for k in ('pev_name','city','state','route_name','requested_by_name','commercial_owner_name','failure_reason','driver_note')).lower()
            if q not in hay:continue
        out.append(x)
    return out

def _pdf_text(v):
    return str(v or '').replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')

def _report_date(v):
    value=str(v or '').strip()
    match=re.match(r'^(\d{4})-(\d{2})-(\d{2})',value)
    return f'{match.group(3)}/{match.group(2)}/{match.group(1)}' if match else (value or '—')

def _report_weight(v,empty='—'):
    if v in (None,''):return empty
    try:value=float(v)
    except (TypeError,ValueError):return empty
    return f'{value:,.2f} kg'.replace(',','X').replace('.',',').replace('X','.')

def build_collections_pdf(items,date_from,date_to,filters=None):
    # ReportLab custa uma parte relevante do cold start no plano gratuito do
    # Render. Carregue-o somente quando alguém solicitar o relatório.
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.enums import TA_CENTER
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, LongTable, TableStyle, Table, Flowable

    filters=filters or {}
    buf=io.BytesIO();styles=getSampleStyleSheet()
    green=colors.HexColor('#0B4F2F');green2=colors.HexColor('#176B43');gold=colors.HexColor('#B8860B')
    pale=colors.HexColor('#F5F8F5');line=colors.HexColor('#D8E0DA');muted=colors.HexColor('#5E6862');red=colors.HexColor('#A23A2A')
    title=ParagraphStyle('ReportTitle',parent=styles['Title'],fontName='Helvetica-Bold',fontSize=22,leading=25,textColor=green,spaceAfter=5)
    subtitle=ParagraphStyle('Subtitle',parent=styles['BodyText'],fontName='Helvetica',fontSize=8.5,leading=11,textColor=muted)
    small=ParagraphStyle('Small',parent=styles['BodyText'],fontName='Helvetica',fontSize=7.2,leading=9,textColor=colors.HexColor('#25312B'))
    small_b=ParagraphStyle('SmallB',parent=small,fontName='Helvetica-Bold',textColor=green)
    kpi_label=ParagraphStyle('KpiLabel',parent=small,fontName='Helvetica-Bold',fontSize=6.6,leading=8,alignment=TA_CENTER,textColor=muted)
    kpi_num=ParagraphStyle('KpiNum',parent=styles['BodyText'],fontName='Helvetica-Bold',fontSize=13.5,leading=16,alignment=TA_CENTER,textColor=green)
    doc=SimpleDocTemplate(buf,pagesize=A4,rightMargin=28,leftMargin=28,topMargin=24,bottomMargin=34,title='Relatório Operacional de Coletas e Entregas - Cassola Ambiental')
    content_width=A4[0]-doc.leftMargin-doc.rightMargin

    total=len(items);collections=sum(1 for x in items if x.get('service_type','collection')=='collection');deliveries=total-collections
    completed=sum(1 for x in items if x.get('status')=='completed');failed=sum(1 for x in items if x.get('status')=='failed');total_weight=sum(float(x.get('collected_weight_kg') or 0) for x in items);rate=round((completed/total*100),1) if total else 0
    logo_path=os.path.join(STATIC_DIR,'cassola-logo.jpeg')
    class CroppedLogo(Flowable):
        """Exibe o logo oficial sem a faixa preta incorporada no rodapé do JPEG."""
        def __init__(self,path,width=75):
            super().__init__();self.path=str(path);self.width=width
            self.full_height=width*(1280/1264);self.crop_height=self.full_height*(60/1280)
            self.height=self.full_height-self.crop_height
        def draw(self):
            self.canv.saveState();clip=self.canv.beginPath();clip.rect(0,0,self.width,self.height)
            self.canv.clipPath(clip,stroke=0,fill=0)
            self.canv.drawImage(self.path,0,-self.crop_height,width=self.width,height=self.full_height,preserveAspectRatio=False,mask='auto')
            self.canv.restoreState()
    logo=CroppedLogo(logo_path) if os.path.exists(logo_path) else Paragraph('CASSOLA AMBIENTAL',small_b)
    issue=datetime.now().strftime('%d/%m/%Y %H:%M')
    header_right=Table([[Paragraph('CASSOLA AMBIENTAL',ParagraphStyle('Brand',parent=title,fontSize=14,leading=16)),Paragraph(f'<b>Emitido:</b> {issue}',small)],
                        [Paragraph('Tecnologia e sustentabilidade na operação.',ParagraphStyle('BrandSub',parent=subtitle,textColor=gold,alignment=TA_CENTER)),Paragraph(f'<b>Período:</b> {_report_date(date_from)} a {_report_date(date_to)}',small)],
                        [Paragraph('Relatório Operacional de<br/>Coletas e Entregas',title),'']],colWidths=[315,142])
    header_right.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'TOP'),('ALIGN',(1,0),(1,-1),'RIGHT'),('LEFTPADDING',(0,0),(-1,-1),0),('RIGHTPADDING',(0,0),(-1,-1),0),('TOPPADDING',(0,0),(-1,-1),1),('BOTTOMPADDING',(0,0),(-1,-1),1)]))
    head=Table([[logo,header_right]],colWidths=[82,457]);head.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'MIDDLE'),('LINEBELOW',(0,0),(-1,-1),1,gold),('BOTTOMPADDING',(0,0),(-1,-1),10),('LEFTPADDING',(0,0),(-1,-1),0),('RIGHTPADDING',(0,0),(-1,-1),0)]))

    status_map={'all':'Todos','completed':'Realizadas','failed':'Não realizadas','pending':'Pendentes','arrived':'No local','skipped':'Puladas'}
    type_map={'all':'Todos','collection':'Coleta','delivery':'Entrega'}
    pev_name='Todos'; route_name='Todas'; commercial_name=filters.get('commercial_name') or 'Todos'
    if filters.get('pev') not in (None,'','all') and items: pev_name=items[0].get('pev_name') or 'PEV selecionada'
    if filters.get('route') not in (None,'','all') and items: route_name=items[0].get('route_name') or 'Rota selecionada'
    if filters.get('commercial') not in (None,'','all') and items and not filters.get('commercial_name'): commercial_name=items[0].get('commercial_owner_name') or 'Comercial selecionado'
    filter_data=[[Paragraph('<b>FILTROS</b>',small_b),Paragraph(f'<b>Período</b><br/>{_report_date(date_from)} a {_report_date(date_to)}',small),Paragraph(f'<b>Comercial</b><br/>{_pdf_text(commercial_name)}',small),Paragraph(f'<b>PEV</b><br/>{_pdf_text(pev_name)}',small),Paragraph(f'<b>Rota</b><br/>{_pdf_text(route_name)}',small),Paragraph(f'<b>Tipo</b><br/>{type_map.get(filters.get("service_type","all"),"Todos")}',small),Paragraph(f'<b>Status</b><br/>{status_map.get(filters.get("status","all"),"Todos")}',small)]]
    filter_table=Table(filter_data,colWidths=[45,83,82,105,80,70,74]);filter_table.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,-1),pale),('BOX',(0,0),(-1,-1),.6,line),('INNERGRID',(1,0),(-1,-1),.35,line),('VALIGN',(0,0),(-1,-1),'MIDDLE'),('LEFTPADDING',(0,0),(-1,-1),7),('RIGHTPADDING',(0,0),(-1,-1),7),('TOPPADDING',(0,0),(-1,-1),7),('BOTTOMPADDING',(0,0),(-1,-1),7)]))

    kpis=[('Total de visitas',total),('Coletas',collections),('Entregas',deliveries),('Realizadas',completed),('Não realizadas',failed),('Taxa de realização',f'{rate:.1f}%'.replace('.',',')),('Peso coletado',_report_weight(total_weight,'0,00 kg'))]
    kpi_table=Table([[Paragraph(label,kpi_label) for label,_ in kpis],[Paragraph(str(value),kpi_num) for _,value in kpis]],colWidths=[content_width/7]*7,rowHeights=[20,26])
    kpi_table.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'MIDDLE'),('ALIGN',(0,0),(-1,-1),'CENTER'),('LINEAFTER',(0,0),(-2,-1),.35,line),('TEXTCOLOR',(4,1),(4,1),red),('LEFTPADDING',(0,0),(-1,-1),3),('RIGHTPADDING',(0,0),(-1,-1),3),('TOPPADDING',(0,0),(-1,-1),2),('BOTTOMPADDING',(0,0),(-1,-1),2)]))

    story=[head,Spacer(1,12),filter_table,Spacer(1,12),kpi_table,Spacer(1,12)]
    if filters.get('show_comparison') and filters.get('commercial','all')=='all':
        grouped={}
        for oid,p in (filters.get('portfolio') or {}).items(): grouped[str(oid)]={'name':p.get('name') or 'Comercial','pevs_total':int(p.get('pevs') or 0),'pevs':set(),'visits':0,'collections':0,'deliveries':0,'completed':0,'failed':0,'weight':0}
        for x in items:
            oid=str(x.get('commercial_owner_id') or '')
            if not oid: continue
            g=grouped.setdefault(oid,{'name':x.get('commercial_owner_name') or 'Comercial','pevs_total':0,'pevs':set(),'visits':0,'collections':0,'deliveries':0,'completed':0,'failed':0,'weight':0})
            g['pevs'].add(x.get('pev_id'));g['visits']+=1
            if x.get('service_type','collection')=='collection':g['collections']+=1
            else:g['deliveries']+=1
            if x.get('status')=='completed':g['completed']+=1
            elif x.get('status')=='failed':g['failed']+=1
            g['weight']+=float(x.get('collected_weight_kg') or 0)
        if grouped:
            comp_head=ParagraphStyle('CompHead',parent=small_b,textColor=colors.white,alignment=TA_CENTER)
            comp_rows=[[Paragraph('Comercial',comp_head),Paragraph('PEVs',comp_head),Paragraph('Visitas',comp_head),Paragraph('Coletas',comp_head),Paragraph('Entregas',comp_head),Paragraph('Realizadas',comp_head),Paragraph('Taxa',comp_head),Paragraph('Peso',comp_head)]]
            for g in sorted(grouped.values(),key=lambda z:z['name'].lower()):
                r=round(g['completed']/g['visits']*100,1) if g['visits'] else 0
                comp_rows.append([Paragraph(_pdf_text(g['name']),small),Paragraph(str(g.get('pevs_total') or len(g['pevs'])),small),Paragraph(str(g['visits']),small),Paragraph(str(g['collections']),small),Paragraph(str(g['deliveries']),small),Paragraph(str(g['completed']),small),Paragraph(f'{r:.1f}%'.replace('.',','),small),Paragraph(_report_weight(g['weight'],'0,00 kg'),small)])
            comp=Table(comp_rows,repeatRows=1,colWidths=[132,42,49,54,54,61,55,92])
            comp.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),green),('TEXTCOLOR',(0,0),(-1,0),colors.white),('GRID',(0,0),(-1,-1),.35,line),('VALIGN',(0,0),(-1,-1),'MIDDLE'),('ALIGN',(1,1),(-1,-1),'CENTER'),('FONTNAME',(0,1),(-1,-1),'Helvetica'),('FONTSIZE',(0,1),(-1,-1),7.2),('LEFTPADDING',(0,0),(-1,-1),5),('RIGHTPADDING',(0,0),(-1,-1),5),('TOPPADDING',(0,0),(-1,-1),5),('BOTTOMPADDING',(0,0),(-1,-1),5)]))
            story += [Paragraph('Comparativo por Comercial',ParagraphStyle('Section',parent=small_b,fontSize=10,leading=13)),Spacer(1,5),comp,Spacer(1,12)]
    if filters.get('pev') not in (None,'','all'):
        last=max((x for x in items if x.get('route_date')),key=lambda x:(str(x.get('route_date')),str(x.get('completed_at') or x.get('arrived_at') or '')),default=None)
        selected=Table([[Paragraph('<b>PEV SELECIONADO</b><br/><font size="12"><b>'+_pdf_text(pev_name)+'</b></font>',small),Paragraph(f'<b>Visitas</b><br/><font size="14"><b>{total}</b></font>',small),Paragraph(f'<b>Coletas</b><br/><font size="14"><b>{collections}</b></font>',small),Paragraph(f'<b>Entregas</b><br/><font size="14"><b>{deliveries}</b></font>',small),Paragraph(f'<b>Peso</b><br/><font size="12"><b>{_report_weight(total_weight,"0,00 kg")}</b></font>',small),Paragraph(f'<b>Última visita</b><br/>{_report_date((last or {}).get("route_date"))}',small)]],colWidths=[164,61,61,61,96,96])
        selected.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,-1),colors.HexColor('#F1F7F2')),('BOX',(0,0),(-1,-1),.7,colors.HexColor('#BFD3C5')),('INNERGRID',(1,0),(-1,-1),.35,colors.HexColor('#CAD8CE')),('VALIGN',(0,0),(-1,-1),'MIDDLE'),('LEFTPADDING',(0,0),(-1,-1),8),('RIGHTPADDING',(0,0),(-1,-1),8),('TOPPADDING',(0,0),(-1,-1),8),('BOTTOMPADDING',(0,0),(-1,-1),8)]))
        story += [selected,Spacer(1,12)]

    header=['Data','Tipo','PEV / Local','Rota','Peso','Status','Observação']
    rows=[[Paragraph(h,ParagraphStyle('TH',parent=small_b,textColor=colors.white,alignment=TA_CENTER)) for h in header]]
    status_label={'completed':'Realizada','failed':'Não realizada','arrived':'No local','skipped':'Pulada','pending':'Pendente'}
    for x in items:
        note=x.get('failure_reason') or x.get('driver_note') or ''
        location=' / '.join(v for v in (str(x.get('city') or '').strip(),str(x.get('state') or '').strip()) if v)
        owner=str(x.get('commercial_owner_name') or '').strip()
        context=' • '.join(v for v in (location,(f'Comercial: {owner}' if owner else '')) if v)
        pev_cell=f'<b>{_pdf_text(x.get("pev_name") or "PEV")}</b>'+(f'<br/><font color="#5E6862" size="6.5">{_pdf_text(context)}</font>' if context else '')
        rows.append([Paragraph(_report_date(x.get('route_date')),small),Paragraph(_pdf_text(SERVICE_TYPE_LABEL.get(x.get('service_type','collection'),'Coleta')),small),Paragraph(pev_cell,small),Paragraph(_pdf_text(x.get('route_name')),small),Paragraph(_report_weight(x.get('collected_weight_kg')),small),Paragraph(_pdf_text(status_label.get(x.get('status'),x.get('status'))),small),Paragraph(_pdf_text(note or '—'),small)])
    if not items:rows.append([Paragraph('Nenhum registro encontrado para os filtros selecionados.',small),'','','','','',''])
    table=LongTable(rows,repeatRows=1,colWidths=[52,51,139,78,67,74,78])
    style=[('BACKGROUND',(0,0),(-1,0),green),('TEXTCOLOR',(0,0),(-1,0),colors.white),('GRID',(0,0),(-1,-1),0.3,line),('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),5),('RIGHTPADDING',(0,0),(-1,-1),5),('TOPPADDING',(0,0),(-1,-1),5),('BOTTOMPADDING',(0,0),(-1,-1),5)]
    if not items:style += [('SPAN',(0,1),(-1,1)),('ALIGN',(0,1),(-1,1),'CENTER'),('TOPPADDING',(0,1),(-1,1),12),('BOTTOMPADDING',(0,1),(-1,1),12)]
    for i,x in enumerate(items,start=1):
        if x.get('status')=='failed': style.append(('TEXTCOLOR',(5,i),(5,i),red))
        elif x.get('status')=='completed': style.append(('TEXTCOLOR',(5,i),(5,i),green2))
        if i%2==0: style.append(('BACKGROUND',(0,i),(-1,i),colors.HexColor('#FAFCFA')))
    table.setStyle(TableStyle(style));story.append(table)

    def footer(canvas,doc):
        canvas.saveState();w,h=A4
        canvas.setStrokeColor(gold);canvas.setLineWidth(.6);canvas.line(28,24,w-28,24)
        canvas.setFont('Helvetica',7);canvas.setFillColor(muted);canvas.drawString(28,12,'Cassola Ambiental - Relatório operacional gerado pelo Rota Próxima')
        canvas.drawRightString(w-28,12,f'Página {doc.page}');canvas.restoreState()
    doc.build(story,onFirstPage=footer,onLaterPages=footer);return buf.getvalue()

def build_collections_xlsx(items,date_from,date_to,filters=None):
    # Importação preguiçosa para não aumentar o tempo de inicialização do Render.
    import xlsxwriter

    filters=filters or {};buf=io.BytesIO()
    workbook=xlsxwriter.Workbook(buf,{'in_memory':True})
    workbook.set_properties({
        'title':'Relatório Operacional de Coletas e Entregas',
        'subject':'Operações registradas no Rota Próxima',
        'company':'Cassola Ambiental',
    })
    green='#0B4F2F';green2='#176B43';gold='#B8860B';pale='#F1F7F2';line='#D8E0DA';muted='#5E6862';red='#A23A2A'
    brand=workbook.add_format({'bold':True,'font_size':13,'font_color':green,'align':'center','valign':'vcenter'})
    title=workbook.add_format({'bold':True,'font_size':19,'font_color':green,'align':'center','valign':'vcenter'})
    subtitle=workbook.add_format({'font_size':9,'font_color':gold,'align':'center','valign':'vcenter'})
    filter_fmt=workbook.add_format({'font_size':9,'font_color':'#25312B','bg_color':'#F5F8F5','border':1,'border_color':line,'text_wrap':True,'valign':'vcenter'})
    kpi_label=workbook.add_format({'bold':True,'font_size':8,'font_color':muted,'align':'center','valign':'vcenter','bg_color':pale,'top':1,'left':1,'right':1,'border_color':line})
    kpi_value=workbook.add_format({'bold':True,'font_size':14,'font_color':green,'align':'center','valign':'vcenter','bg_color':pale,'bottom':1,'left':1,'right':1,'border_color':line})
    kpi_bad=workbook.add_format({'bold':True,'font_size':14,'font_color':red,'align':'center','valign':'vcenter','bg_color':pale,'bottom':1,'left':1,'right':1,'border_color':line})
    kpi_percent=workbook.add_format({'bold':True,'font_size':14,'font_color':green,'align':'center','valign':'vcenter','bg_color':pale,'bottom':1,'left':1,'right':1,'border_color':line,'num_format':'0.0%'})
    kpi_weight=workbook.add_format({'bold':True,'font_size':12,'font_color':green,'align':'center','valign':'vcenter','bg_color':pale,'bottom':1,'left':1,'right':1,'border_color':line,'num_format':'#,##0.00'})
    section=workbook.add_format({'bold':True,'font_size':12,'font_color':green,'bottom':1,'bottom_color':gold})
    table_header=workbook.add_format({'bold':True,'font_color':'#FFFFFF','bg_color':green2,'align':'center','valign':'vcenter','border':1,'border_color':line,'text_wrap':True})
    table_body=workbook.add_format({'font_color':'#25312B','valign':'top','border':1,'border_color':line})
    table_band=workbook.add_format({'font_color':'#25312B','valign':'top','border':1,'border_color':line,'bg_color':'#F8FBF8'})
    table_number=workbook.add_format({'font_color':'#25312B','align':'center','border':1,'border_color':line,'num_format':'0'})
    table_percent=workbook.add_format({'font_color':'#25312B','align':'center','border':1,'border_color':line,'num_format':'0.0%'})
    table_weight=workbook.add_format({'font_color':'#25312B','align':'right','border':1,'border_color':line,'num_format':'#,##0.00'})
    date_fmt=workbook.add_format({'num_format':'dd/mm/yyyy','valign':'top'})
    weight_fmt=workbook.add_format({'num_format':'#,##0.00','valign':'top'})

    management=bool(filters.get('show_comparison'))
    status_map={'all':'Todos','completed':'Realizadas','failed':'Não realizadas','pending':'Pendentes','arrived':'No local','skipped':'Puladas'}
    type_map={'all':'Todos','collection':'Coleta','delivery':'Entrega'}
    commercial_name=filters.get('commercial_name') or 'Todos'
    pev_name='Todos';route_name='Todas'
    if filters.get('pev') not in (None,'','all') and items:pev_name=items[0].get('pev_name') or 'PEV selecionado'
    if filters.get('route') not in (None,'','all') and items:route_name=items[0].get('route_name') or 'Rota selecionada'
    filter_text=(f'Período: {_report_date(date_from)} a {_report_date(date_to)}   |   Comercial: {commercial_name}   |   '
                 f'PEV: {pev_name}   |   Rota: {route_name}   |   Tipo: {type_map.get(filters.get("service_type","all"),"Todos")}   |   '
                 f'Status: {status_map.get(filters.get("status","all"),"Todos")}')

    total=len(items);collections=sum(1 for x in items if x.get('service_type','collection')=='collection');deliveries=total-collections
    completed=sum(1 for x in items if x.get('status')=='completed');failed=sum(1 for x in items if x.get('status')=='failed')
    total_weight=sum(float(x.get('collected_weight_kg') or 0) for x in items);rate=(completed/total) if total else 0
    summary=workbook.add_worksheet('Resumo')
    summary.hide_gridlines(2);summary.set_zoom(90);summary.set_landscape();summary.fit_to_pages(1,1);summary.set_margins(.3,.3,.45,.45)
    summary.set_column(0,13,11.5);summary.set_column(0,0,22)
    summary.merge_range(0,0,0,13,'CASSOLA AMBIENTAL',brand)
    summary.merge_range(1,0,1,13,'Tecnologia e sustentabilidade na operação.',subtitle)
    summary.merge_range(2,0,2,13,'Relatório Operacional de Coletas e Entregas',title)
    summary.merge_range(4,0,4,13,filter_text,filter_fmt)
    summary.set_row(0,22);summary.set_row(1,18);summary.set_row(2,34);summary.set_row(4,30)
    kpis=[('Total de visitas',total,kpi_value),('Coletas',collections,kpi_value),('Entregas',deliveries,kpi_value),('Realizadas',completed,kpi_value),('Não realizadas',failed,kpi_bad),('Taxa de realização',rate,kpi_percent),('Peso coletado (kg)',total_weight,kpi_weight)]
    for index,(label,value,value_format) in enumerate(kpis):
        start=index*2;summary.merge_range(6,start,6,start+1,label,kpi_label);summary.merge_range(7,start,7,start+1,value,value_format)
    summary.set_row(6,23);summary.set_row(7,29)

    def aggregate(key_field,name_field,portfolio=None):
        groups={}
        if portfolio:
            for key,value in portfolio.items():groups[str(key)]={'name':value.get('name') or 'Comercial','pevs_total':int(value.get('pevs') or 0),'pevs':set(),'visits':0,'collections':0,'deliveries':0,'completed':0,'failed':0,'weight':0}
        for item in items:
            key=str(item.get(key_field) or '')
            if not key:continue
            group=groups.setdefault(key,{'name':item.get(name_field) or 'Não definido','pevs_total':0,'pevs':set(),'visits':0,'collections':0,'deliveries':0,'completed':0,'failed':0,'weight':0})
            group['pevs'].add(item.get('pev_id'));group['visits']+=1
            group['collections' if item.get('service_type','collection')=='collection' else 'deliveries']+=1
            if item.get('status')=='completed':group['completed']+=1
            elif item.get('status')=='failed':group['failed']+=1
            group['weight']+=float(item.get('collected_weight_kg') or 0)
        return sorted(groups.values(),key=lambda value:value['name'].lower())

    compare_commercial=management and filters.get('commercial','all')=='all'
    summary.merge_range(10,0,10,13,'Comparativo por Comercial' if compare_commercial else 'Resumo por PEV / Local',section)
    summary_headers=(['Comercial','PEVs','Visitas','Coletas','Entregas','Realizadas','Não realizadas','Taxa','Peso coletado (kg)'] if compare_commercial else ['PEV / Local','Visitas','Coletas','Entregas','Realizadas','Não realizadas','Taxa','Peso coletado (kg)'])
    groups=aggregate('commercial_owner_id','commercial_owner_name',filters.get('portfolio') or {}) if compare_commercial else aggregate('pev_id','pev_name')
    for col,header in enumerate(summary_headers):summary.write(12,col,header,table_header)
    for row_index,group in enumerate(groups,start=13):
        base_format=table_band if row_index%2==0 else table_body
        values=([group['name'],group.get('pevs_total') or len(group['pevs']),group['visits'],group['collections'],group['deliveries'],group['completed'],group['failed'],group['completed']/group['visits'] if group['visits'] else 0,group['weight']] if compare_commercial else [group['name'],group['visits'],group['collections'],group['deliveries'],group['completed'],group['failed'],group['completed']/group['visits'] if group['visits'] else 0,group['weight']])
        for col,value in enumerate(values):
            value_format=base_format
            if col>0:value_format=table_number
            if col==len(values)-2:value_format=table_percent
            elif col==len(values)-1:value_format=table_weight
            summary.write(row_index,col,value,value_format)
    if not groups:summary.merge_range(13,0,13,len(summary_headers)-1,'Nenhum registro encontrado para os filtros selecionados.',table_body)
    summary.set_column(0,0,28);summary.set_column(1,len(summary_headers)-1,16);summary.freeze_panes(13,0)
    summary.set_footer('&LCassola Ambiental - Rota Próxima&CResumo operacional&R&P de &N')

    status_label={'completed':'Realizada','failed':'Não realizada','arrived':'No local','skipped':'Pulada','pending':'Pendente'}
    headers=['Data','Tipo de atendimento','PEV / Local','Cidade','UF']
    if management:headers.append('Comercial responsável')
    headers += ['Rota','Peso coletado (kg)','Status','Motivo / observação']
    last_col=len(headers)-1
    data=[]
    for item in items:
        try:route_date=datetime.strptime(str(item.get('route_date') or '')[:10],'%Y-%m-%d')
        except ValueError:route_date=str(item.get('route_date') or '')
        row=[route_date,SERVICE_TYPE_LABEL.get(item.get('service_type','collection'),'Coleta'),item.get('pev_name') or 'PEV',item.get('city') or '',item.get('state') or '']
        if management:row.append(item.get('commercial_owner_name') or 'Não definido')
        row += [item.get('route_name') or 'Rota',float(item.get('collected_weight_kg')) if item.get('collected_weight_kg') not in (None,'') else None,status_label.get(item.get('status'),item.get('status') or ''),item.get('failure_reason') or item.get('driver_note') or '']
        data.append(row)
    sheet=workbook.add_worksheet('Operações')
    sheet.hide_gridlines(2);sheet.set_zoom(85);sheet.set_landscape();sheet.fit_to_pages(1,0);sheet.set_margins(.25,.25,.45,.45)
    sheet.merge_range(0,0,0,last_col,'CASSOLA AMBIENTAL',brand)
    sheet.merge_range(1,0,1,last_col,'Relatório Operacional — Detalhamento',title)
    sheet.merge_range(3,0,3,last_col,filter_text,filter_fmt)
    sheet.set_row(0,22);sheet.set_row(1,32);sheet.set_row(3,30)
    start_row=5
    table_columns=[]
    for header in headers:
        column={'header':header}
        if header=='Data':column['format']=date_fmt
        elif header=='Peso coletado (kg)':column['format']=weight_fmt
        table_columns.append(column)
    if data:
        sheet.add_table(start_row,0,start_row+len(data),last_col,{'name':'TabelaOperacional','data':data,'columns':table_columns,'style':'Table Style Medium 4'})
        sheet.conditional_format(start_row+1,headers.index('Status'),start_row+len(data),headers.index('Status'),{'type':'text','criteria':'containing','value':'Não realizada','format':workbook.add_format({'font_color':red,'bg_color':'#FCECEC'})})
    else:
        for col,header in enumerate(headers):sheet.write(start_row,col,header,workbook.add_format({'bold':True,'font_color':'#FFFFFF','bg_color':green2,'border':1,'border_color':line}))
        sheet.merge_range(start_row+1,0,start_row+1,last_col,'Nenhum registro encontrado para os filtros selecionados.',workbook.add_format({'font_color':muted,'align':'center','valign':'vcenter'}))
    widths={'Data':12,'Tipo de atendimento':20,'PEV / Local':34,'Cidade':18,'UF':7,'Comercial responsável':23,'Rota':18,'Peso coletado (kg)':19,'Status':17,'Motivo / observação':38}
    for col,header in enumerate(headers):sheet.set_column(col,col,widths[header])
    sheet.freeze_panes(start_row+1,0);sheet.repeat_rows(start_row);sheet.set_footer('&LCassola Ambiental - Rota Próxima&CRelatório operacional&R&P de &N')

    workbook.close();buf.seek(0);return buf.getvalue()

class SupaHTTPError(RuntimeError):
    def __init__(self,status,message,public_message=None):
        super().__init__(message)
        self.status=int(status)
        self.public_message=public_message or str(message)

class Supa:
    @staticmethod
    def headers(token=None,prefer=None):
        h={'apikey':SUPABASE_KEY,'Content-Type':'application/json'}
        if token:h['Authorization']=f'Bearer {token}'
        if prefer:h['Prefer']=prefer
        return h
    @staticmethod
    def req(method,table,token,params=None,body=None,prefer=None):
        try:
            r=HTTP.request(method,f'{REST}/{table}',headers=Supa.headers(token,prefer),params=params,json=body,timeout=SUPABASE_HTTP_TIMEOUT)
        except requests.RequestException as e:
            # Não expõe host/stack ao navegador e não repete operações de escrita.
            print(f'[SUPABASE NETWORK ERROR] {method} /rest/v1/{table}: {type(e).__name__}: {e}')
            raise SupaHTTPError(503,str(e),SUPABASE_UNAVAILABLE_MESSAGE) from e
        if not r.ok:
            try:m=r.json().get('message') or r.json().get('error') or r.text
            except:m=r.text
            message=m or f'Erro Supabase {r.status_code}'
            public=SUPABASE_UNAVAILABLE_MESSAGE if r.status_code>=500 else message
            raise SupaHTTPError(r.status_code,message,public)
        if not r.text:return None
        return r.json()
    @staticmethod
    def get(table,token,params=None):
        params=dict(params or {})
        if 'limit' in params:
            return Supa.req('GET',table,token,params=params)
        params.setdefault('order','id.asc')
        offset=int(params.pop('offset',0));rows=[]
        while True:
            page=Supa.req('GET',table,token,params={**params,'limit':'500','offset':str(offset)}) or []
            rows.extend(page)
            if len(page)<500:return rows
            offset+=len(page)
    @staticmethod
    def insert(table,token,body):return Supa.req('POST',table,token,body=body,prefer='return=representation')
    @staticmethod
    def update(table,token,params,body):return Supa.req('PATCH',table,token,params=params,body=body,prefer='return=representation')
    @staticmethod
    def delete(table,token,params):return Supa.req('DELETE',table,token,params=params,prefer='return=representation')
    @staticmethod
    def rpc(name,token,body=None):return Supa.req('POST',f'rpc/{name}',token,body=body or {})


def upload_evidence(token, data_url, path_prefix):
    if not data_url or ',' not in str(data_url):
        raise ValueError('Envie uma foto válida')
    header, payload = str(data_url).split(',',1)
    image_formats={
        'data:image/jpeg;base64':('image/jpeg','jpg'),
        'data:image/png;base64':('image/png','png'),
        'data:image/webp;base64':('image/webp','webp'),
    }
    image_format=image_formats.get(header.lower())
    if not image_format:
        raise ValueError('Formato de foto inválido')
    try:raw=base64.b64decode(payload,validate=True)
    except Exception as exc:raise ValueError('Conteúdo da foto inválido') from exc
    if not raw or len(raw)>8*1024*1024:
        raise ValueError('A foto deve ter no máximo 8 MB')
    mime,ext=image_format
    valid_signature=(
        (mime=='image/jpeg' and raw.startswith(b'\xff\xd8\xff'))
        or (mime=='image/png' and raw.startswith(b'\x89PNG\r\n\x1a\n'))
        or (mime=='image/webp' and len(raw)>=12 and raw[:4]==b'RIFF' and raw[8:12]==b'WEBP')
    )
    if not valid_signature:raise ValueError('Conteúdo da foto inválido')
    path=f"{path_prefix}/{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}.{ext}"
    r=HTTP.post(f'{SUPABASE_URL}/storage/v1/object/rota-evidencias/{path}',headers={'apikey':SUPABASE_KEY,'Authorization':f'Bearer {token}','Content-Type':mime,'x-upsert':'false'},data=raw,timeout=30)
    if not r.ok:
        try:msg=r.json().get('message') or r.json().get('error') or r.text
        except:msg=r.text
        raise RuntimeError(msg or 'Falha ao salvar foto')
    return path

def finalize_evidence_upload(token,evidence,data_url,path_prefix):
    """Production entry points replace this hook with durable SharePoint sync."""
    return None

def route_weighings(token,route_id):
    return Supa.get('route_weighings',token,{'route_id':f'eq.{route_id}','select':'id,route_id,stop_id,pev_id,weight_kg,evidence_id,created_at','order':'created_at.asc'}) or []

def route_evidences(token,route_id):
    return Supa.get('route_evidences',token,{'route_id':f'eq.{route_id}','select':'id,route_id,stop_id,pev_id,evidence_type,storage_path,created_at','order':'created_at.asc'}) or []

def pending_production_weighings(route):
    """Retorna somente coletas concluídas que ainda não receberam pesagem."""
    weighed={int(w.get('stop_id')) for w in route.get('weighings',[]) if w.get('stop_id') is not None}
    return [
        stop for stop in route.get('stops',[])
        if stop.get('status')=='completed'
        and stop.get('service_type')=='collection'
        and int(stop.get('id')) not in weighed
    ]

def route_waiting_for_production(route):
    if not route or route.get('status')!='in_progress':return False
    if any(stop.get('status') in ('pending','arrived') for stop in route.get('stops',[])):return False
    return bool(pending_production_weighings(route))

def production_weighing_items(token):
    rows=Supa.get('route_stops',token,{
        'status':'eq.completed','service_type':'eq.collection',
        'select':'id,route_id,pev_id,pickup_address,sequence,completed_at,service_type,pevs(name,street,number,district,city,state),routes!inner(id,name,route_date,status)',
        'order':'route_id.asc,sequence.asc'
    }) or []
    items=[]
    for row in rows:
        # Defesa adicional: mesmo que a consulta ou a policy seja alterada no
        # futuro, uma Entrega nunca pode atravessar a fronteira da Produção.
        if row.get('service_type')!='collection':continue
        route=row.pop('routes',{}) or {};pev=at_pickup(row.pop('pevs',{}) or {},row.get('pickup_address'))
        items.append({
            'stop_id':row.get('id'),'route_id':row.get('route_id'),'pev_id':row.get('pev_id'),'sequence':row.get('sequence'),'completed_at':row.get('completed_at'),
            'service_type':row.get('service_type'),
            'route_name':route.get('name') or f'Rota {row.get("route_id")}','route_date':route.get('route_date'),
            'pev_name':pev.get('name') or f'PEV {row.get("pev_id")}','street':pev.get('street') or '','number':pev.get('number') or '',
            'district':pev.get('district') or '','city':pev.get('city') or '','state':pev.get('state') or ''
        })
    return items

def try_auto_finish_route(token,user,route_id,lat=None,lng=None):
    route=get_route_full(token,route_id)
    if not route or route.get('status')!='in_progress':return route
    if any(s.get('status') in ('pending','arrived') for s in route.get('stops',[])):return route
    if pending_production_weighings(route):return route
    Supa.update('routes',token,{'id':f'eq.{route_id}','status':'eq.in_progress'},{'status':'finished','finished_at':now_iso(),'finished_lat':lat,'finished_lng':lng})
    audit(token,user,'finish','route',route_id,'Rota finalizada automaticamente após conclusão das paradas e pesagens',None,None,{'automatic':True})
    route=get_route_full(token,route_id);route['auto_finished']=True
    return route

def edge(action,body=None,token=None):
    h={'apikey':SUPABASE_KEY,'Content-Type':'application/json'}
    if token:h['Authorization']=f'Bearer {token}'
    # Login e operações administrativas não reutilizam a cookie jar da sessão
    # HTTP global. Assim uma resposta de autenticação nunca contamina outro aparelho.
    try:
        r=stateless_post(ADMIN_FN,headers=h,json={**(body or {}),'action':action},timeout=20)
    except requests.RequestException as exc:
        raise SupaHTTPError(503,'Falha de conexão com rota-admin',SUPABASE_UNAVAILABLE_MESSAGE) from exc
    if r.status_code >= 500:
        raise SupaHTTPError(503,f'rota-admin: HTTP {r.status_code}',SUPABASE_UNAVAILABLE_MESSAGE)
    try:d=r.json()
    except:d={'error':r.text}
    if not r.ok and r.status_code in (403,409,429):
        raise SupaHTTPError(r.status_code,f'rota-admin: HTTP {r.status_code}',d.get('error') or 'Acesso indisponível.')
    if not r.ok:raise RuntimeError(d.get('error') or f'Erro {r.status_code}')
    return d

def audit(token,user,action,entity_type,entity_id,summary,before=None,after=None,metadata=None):
    try:Supa.insert('audit_logs',token,{'actor_id':user['id'],'action':action,'entity_type':entity_type,'entity_id':str(entity_id) if entity_id is not None else None,'summary':summary,'before_data':before,'after_data':after,'metadata':metadata or {}})
    except Exception as e:print('audit:',e)

def first(rows):return rows[0] if rows else None

def geocode_pev_and_persist(token,pev,force=False):
    if not force and pev.get('lat') is not None and pev.get('lng') is not None:
        return {'id':pev.get('id'),'lat':float(pev['lat']),'lng':float(pev['lng']),'updated':False,'confirmed':bool(pev.get('location_confirmed')),'source':'existing'}
    d=geocode_address_detailed(pev)
    Supa.update('pevs',token,{'id':f'eq.{pev["id"]}'},{'lat':d['lat'],'lng':d['lng'],'location_confirmed':d['confirmed']})
    pev['lat']=d['lat'];pev['lng']=d['lng'];pev['location_confirmed']=d['confirmed']
    return {'id':pev.get('id'),'lat':d['lat'],'lng':d['lng'],'updated':True,'confirmed':d['confirmed'],'source':d['source']}

def ensure_pev_coords(token,pev):
    if pev.get('lat') is not None and pev.get('lng') is not None:return float(pev['lat']),float(pev['lng'])
    r=geocode_pev_and_persist(token,pev);return r['lat'],r['lng']

def pickup_for_request(pev, data):
    fields = ('pickup_cep', 'pickup_street', 'pickup_number')
    if not pev.get('requires_pickup_address'):
        if any(data.get(k) for k in (*fields,'pickup_phone','pickup_contact_name','pickup_whatsapp')):
            raise ValueError('Esta PEV usa o endereço do cadastro.')
        return None
    cep, street, number = (str(data.get(k) or '').strip() for k in fields)
    if not re.fullmatch(r'[0-9]{5}-?[0-9]{3}', cep):
        raise ValueError('Informe um CEP de coleta com oito dígitos.')
    if not street or len(street) > 160 or not number or len(number) > 20:
        raise ValueError('Informe a rua e o número da coleta (ou s/n).')
    phone = str(data.get('pickup_phone') or '').strip()
    name = str(data.get('pickup_contact_name') or '').strip()
    whatsapp = data.get('pickup_whatsapp') in ('1', True)
    if len(name)>100:
        raise ValueError('O nome do responsável deve ter até 100 caracteres.')
    if phone and (len(phone)>24 or not re.fullmatch(r'[+0-9() .-]+',phone)
                  or not re.fullmatch(r'(?:55)?[1-9][0-9]{9,10}',re.sub(r'[^0-9]','',phone))):
        raise ValueError('Informe um telefone do responsável com DDD.')
    if whatsapp and not phone:
        raise ValueError('Informe o telefone para habilitar o WhatsApp.')
    try:
        postal = viacep_lookup(cep)
    except requests.RequestException as exc:
        raise ValueError('Não foi possível consultar o CEP agora. Tente enviar novamente.') from exc
    return {'contact_name':name,'phone':phone,'whatsapp':whatsapp,'cep': postal['cep'], 'street': street, 'number': number,
            'city': postal['city'], 'state': postal['state'], 'district': postal.get('district') or ''}


def pickup_history(token, user, pev_id):
    # RLS is preserved; scope explicitly to the commercial portfolio / driver's routes too.
    criteria = {'pevs.requires_pickup_address': 'eq.true',
        'or': '(arrived_at.not.is.null,and(status.eq.completed,completed_lat.not.is.null))',
        'select': 'id,arrived_at,completed_at,arrived_lat,arrived_lng,pickup_address,pevs!inner(id)',
        'order': 'id.desc'}
    if pev_id is not None:criteria['pev_id']=f'eq.{pev_id}'
    if user['role'] == 'commercial':
        criteria['pevs.commercial_owner_id'] = f'eq.{user["id"]}'
    elif user['role'] == 'driver':
        criteria['select'] += ',routes!inner(id)'
        criteria['routes.driver_id'] = f'eq.{user["id"]}'
    else:
        raise ValueError('Sem permissão')
    rows = Supa.get('route_stops', token, criteria)
    seen, items = set(), []
    for row in sorted(rows, key=lambda r:r.get('arrived_at') or r.get('completed_at') or '', reverse=True):
        address = row.get('pickup_address') or {}
        if address:
            key = (clean_cep(address.get('cep')),str(address.get('street')).strip().casefold(),str(address.get('number')).strip().casefold())
            place = {k: address.get(k) for k in ('cep','street','number','district','city','state','lat','lng','contact_name','phone','whatsapp')}
        elif row.get('arrived_lat') is not None and row.get('arrived_lng') is not None:
            # Legacy: GPS at arrival is known; the address at the time is not.
            key = (round(row['arrived_lat'],5),round(row['arrived_lng'],5))
            place = {'lat':row['arrived_lat'], 'lng':row['arrived_lng']}
        else:
            continue
        if key not in seen:
            seen.add(key)
            items.append({**place,'visited_at': row.get('arrived_at') or row.get('completed_at')})
        if len(items)==30:break
    return items


def at_pickup(pev, address):
    if not address and not pev.get('requires_pickup_address'):
        return pev
    address = address or {}
    # Never inherit a fixed entrance, complement or coordinates from the PEV.
    return {**pev, **{k: address.get(k) for k in
            ('street','number','district','city','state','cep','complement','lat','lng')},
            'contact_name':address.get('contact_name'), 'contact_role':None,
            'phone':address.get('phone'), 'whatsapp':address.get('whatsapp') is True,
            'location_confirmed': False, 'pickup_address': address}


def planning_locations(token, ids, stops):
    """Keep request identity even when two stops share one PEV."""
    pevs = Supa.get('pevs', token, {'id': 'in.('+','.join(map(str,set(ids)))+')', 'select': '*'})
    by_id = {p['id']: p for p in pevs}
    if not stops:
        stops = [{'pev_id': pid} for pid in ids]
    if sorted(int(s['pev_id']) for s in stops) != sorted(ids):
        raise ValueError('Seleção de paradas inconsistente.')
    request_ids = {int(s['request_id']) for s in stops if s.get('request_id')}
    requests_by_id = {}
    if request_ids:
        rows = Supa.get('scheduling_requests', token, {
            'id': 'in.('+','.join(map(str,request_ids))+')', 'status': 'eq.pending',
            'select': 'id,pev_id,pickup_address'})
        requests_by_id = {r['id']: r for r in rows}
    items, points = [], []
    for stop in stops:
        pid = int(stop['pev_id'])
        if pid not in by_id:
            raise ValueError('PEV não disponível para planejamento.')
        pev = by_id[pid]
        if pev.get('requires_pickup_address'):
            if not (requests_by_id.get(int(stop.get('request_id') or 0)) or {}).get('pickup_address'):
                raise ValueError('Para a Meta, selecione uma solicitação com endereço de coleta.')
            if stop.get('service_type') not in (None,'','collection'):
                raise ValueError('A Meta Reciclagem aceita somente coleta.')
        if stop.get('request_id'):
            req = requests_by_id.get(int(stop['request_id']))
            if not req or req['pev_id'] != pid:
                raise ValueError('Solicitação indisponível para esta PEV. Atualize a lista.')
            address = req.get('pickup_address')
            if address:
                if address.get('lat') is None or address.get('lng') is None:
                    try:
                        geo = geocode_address_detailed(address)
                    except ValueError as exc:
                        raise ValueError('Não foi possível localizar o endereço da solicitação de coleta no mapa.') from exc
                    address = {**address, 'lat': geo['lat'], 'lng': geo['lng'], 'geo_source': geo.get('source')}
                    updated = Supa.update('scheduling_requests', token,
                        {'id': f'eq.{req["id"]}', 'status': 'eq.pending'}, {'pickup_address': address})
                    if not updated:
                        raise ValueError('A solicitação mudou. Atualize a lista.')
                pev = at_pickup(pev, address)
        items.append(pev)
        points.append(ensure_pev_coords(token, pev))
    return stops, items, points


def settings_origin(token):
    s=first(Supa.get('settings',token,{'id':'eq.1','select':'*'}))
    if not s:raise ValueError('Configure o ponto de saída')
    if s.get('origin_lat') is None or s.get('origin_lng') is None:
        lat,lng=geocode_address({'street':s.get('origin_street'),'number':s.get('origin_number'),'district':s.get('origin_district'),'city':s.get('origin_city'),'state':s.get('origin_state'),'cep':s.get('origin_cep')})
        Supa.update('settings',token,{'id':'eq.1'},{'origin_lat':lat,'origin_lng':lng});s['origin_lat']=lat;s['origin_lng']=lng
    return {'name':s.get('origin_name'),'cep':s.get('origin_cep'),'street':s.get('origin_street'),'number':s.get('origin_number'),'complement':s.get('origin_complement'),'district':s.get('origin_district'),'city':s.get('origin_city'),'state':s.get('origin_state'),'lat':float(s['origin_lat']),'lng':float(s['origin_lng'])}

def schedule_conflicts(stops):
    timed=[]
    for s in sorted(stops,key=lambda x:x.get('sequence',0)):
        m=hhmm_to_minutes(s.get('exact_time'))
        if m is not None: timed.append((m,s))
    warnings=[]
    for (ma,a),(mb,b) in zip(timed,timed[1:]):
        travel=0
        for s in stops:
            if a.get('sequence',0)<s.get('sequence',0)<=b.get('sequence',0): travel+=(float(s.get('planned_duration_s') or 0)/60)
        gap=(mb-ma) if mb>=ma else (mb+24*60-ma)
        if travel>max(0,gap-3): warnings.append(f"Conflito de horário: {a.get('pev_name','parada')} às {str(a.get('exact_time'))[:5]} e {b.get('pev_name','parada')} às {str(b.get('exact_time'))[:5]} exigem aproximadamente {round(travel)} min de deslocamento.")
    return warnings

def get_route_full(token,route_id):
    r=first(Supa.get('routes',token,{'id':f'eq.{route_id}','select':'*,profiles!routes_driver_id_fkey(name)'}))
    if not r:return None
    stops=Supa.get('route_stops',token,{'route_id':f'eq.{route_id}','select':'*,pevs(*),scheduling_requests(exact_time,window_start,window_end,notes)','order':'sequence.asc'})
    out={**r,'driver_name':(r.get('profiles') or {}).get('name','')};out.pop('profiles',None)
    o=out.get('origin_json') or {};out['origin']=o
    mapped=[]
    for s in stops:
        p=at_pickup(s.pop('pevs',{}) or {},s.get('pickup_address'));rq=s.pop('scheduling_requests',{}) or {}
        x={**s,'requires_pickup_address':bool(p.get('requires_pickup_address')),'pev_name':p.get('name'),'street':p.get('street'),'number':p.get('number'),'complement':p.get('complement'),'district':p.get('district'),'city':p.get('city'),'state':p.get('state'),'cep':p.get('cep'),'lat':p.get('lat'),'lng':p.get('lng'),'location_confirmed':p.get('location_confirmed'),'contact_name':p.get('contact_name'),'contact_role':p.get('contact_role'),'phone':p.get('phone'),'whatsapp':p.get('whatsapp'),'notes':rq.get('notes') or '','window_start':s.get('window_start') or rq.get('window_start') or '','window_end':s.get('window_end') or rq.get('window_end') or '','exact_time':s.get('exact_time') or rq.get('exact_time') or ''}
        mapped.append(x)
    out['stops']=mapped;out['weighings']=route_weighings(token,route_id);out['evidences']=route_evidences(token,route_id);loc=Supa.get('driver_location_updates',token,{'route_id':f'eq.{route_id}','select':'lat,lng,accuracy_m,recorded_at','order':'recorded_at.desc','limit':'1'}) or [];out['last_location']=loc[0] if loc else None;out['schedule_warnings']=schedule_conflicts(mapped);out['timeline']=route_timeline(token,out);return out


def route_timeline(token,route):
    events=[]
    driver=route.get('driver_name') or 'Motorista'
    if route.get('started_at'): events.append({'type':'route_started','at':route.get('started_at'),'label':f'{driver} iniciou a rota','lat':route.get('started_lat'),'lng':route.get('started_lng')})
    for st in route.get('stops') or []:
        name=st.get('pev_name') or 'PEV';kind=SERVICE_TYPE_LABEL.get(st.get('service_type','collection'),'Coleta')
        if st.get('arrived_at'): events.append({'type':'stop_arrived','at':st.get('arrived_at'),'label':f'{driver} chegou em {name}','stop_id':st.get('id'),'pev_name':name,'lat':st.get('arrived_lat'),'lng':st.get('arrived_lng')})
        if st.get('completed_at'):
            if st.get('status')=='failed': label=f'{kind} não realizada em {name}'
            else: label=f'{kind} concluída em {name}'
            events.append({'type':'stop_failed' if st.get('status')=='failed' else 'stop_completed','at':st.get('completed_at'),'label':label,'stop_id':st.get('id'),'pev_name':name,'reason':st.get('failure_reason') or '','note':st.get('driver_note') or '','arrived_at':st.get('arrived_at'),'lat':st.get('completed_lat'),'lng':st.get('completed_lng')})
    try:
        logs=Supa.get('audit_logs',token,{'entity_type':'eq.route','entity_id':f'eq.{route.get("id")}','action':'eq.recalculate','select':'created_at,summary,metadata','order':'created_at.asc'})
        for a in logs or []:events.append({'type':'recalculate','at':a.get('created_at'),'label':'Motorista recalculou o restante da rota','metadata':a.get('metadata') or {}})
    except Exception:pass
    if route.get('finished_at'): events.append({'type':'route_finished','at':route.get('finished_at'),'label':'Rota finalizada após conclusão das paradas e pesagens','lat':route.get('finished_lat'),'lng':route.get('finished_lng')})
    events.sort(key=lambda e:str(e.get('at') or ''))
    return events

def reorder_route_for_exact_times(token,route_id,start_lat=None,start_lng=None,local_time=''):
    route=get_route_full(token,route_id);pending=[s for s in route['stops'] if s['status']=='pending']
    if not pending:return []
    if start_lat is None or start_lng is None:
        o=route.get('origin') or settings_origin(token);start_lat,start_lng=o.get('lat'),o.get('lng')
    points=[(float(start_lat),float(start_lng))]
    # get_route_full already joined the PEV data, so avoid one extra database
    # lookup per stop. Only geocode/update a PEV if coordinates are missing.
    for s in pending:
        if s.get('lat') is not None and s.get('lng') is not None:
            points.append((float(s['lat']),float(s['lng'])))
        elif s.get('requires_pickup_address'):
            raise ValueError('A parada da Meta não tem endereço de coleta registrado.')
        else:
            p=first(Supa.get('pevs',token,{'id':f'eq.{s["pev_id"]}','select':'*'}))
            points.append(ensure_pev_coords(token,p))
    dist,dur,_=osrm_matrix(points);pri={i+1:pending[i].get('priority','normal') for i in range(len(pending))};exact={i+1:pending[i].get('exact_time') for i in range(len(pending)) if pending[i].get('exact_time')}
    order,warnings=optimize_order_with_exact_times(dist,dur,pri,exact,hhmm_to_minutes(local_time),'best')
    slots=sorted(st['sequence'] for st in pending);prev=0;updates=[]
    for pos,idx in enumerate(order,start=1):
        st=pending[idx-1]
        updates.append({'id':st['id'],'sequence':slots[pos-1],'planned_distance_m':dist[prev][idx] or 0,'planned_duration_s':dur[prev][idx] or 0})
        prev=idx
    Supa.rpc('apply_stop_reorder',token,{'p_route_id':route_id,'p_updates':updates})
    return warnings

class AppHandler(BaseHTTPRequestHandler):
    server_version='RotaProxima/3.0'
    protocol_version='HTTP/1.1'
    def handle_one_request(self):
        # O proxy do Render reaproveita conexões HTTP/1.1. Cabeçalhos de login,
        # refresh ou logout pertencem somente à requisição que os criou.
        self.pending_headers=[]
        return super().handle_one_request()
    def route_path(self):return urllib.parse.urlparse(self.path).path
    def query(self):return urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
    def read_json(self):
        n=int(self.headers.get('Content-Length','0') or 0)
        if n<0 or n>4_000_000:raise ValueError('Arquivo acima do limite. Reduza a imagem e tente novamente.')
        return json.loads(self.rfile.read(n).decode() or '{}') if n else {}
    def cookies(self):
        c=SimpleCookie();c.load(self.headers.get('Cookie',''));return {k:v.value for k,v in c.items()}
    def is_secure_request(self):
        forwarded=(self.headers.get('X-Forwarded-Proto') or '').split(',')[0].strip().lower()
        return FORCE_SECURE_COOKIES or forwarded=='https'
    def common_security_headers(self):
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','SAMEORIGIN')
        self.send_header('Referrer-Policy','same-origin')
        self.send_header('Permissions-Policy','geolocation=(self)')
        if self.is_secure_request():
            self.send_header('Strict-Transport-Security','max-age=15552000; includeSubDomains')
    def _client_disconnected(self,exc):
        self.close_connection=True
        method=getattr(self,'command','?')
        path=urllib.parse.urlparse(getattr(self,'path','?')).path or '?'
        print(f'[CLIENT DISCONNECTED] {method} {path}: {type(exc).__name__}')
    def _send_payload(self,raw,content_type,status=200,cache_control='no-store',extra_headers=None):
        # Consome os cabeçalhos uma única vez, antes de escrever a resposta. Isso
        # também evita que uma desconexão do cliente os carregue para o próximo uso
        # da mesma conexão persistente pelo proxy.
        pending_headers=tuple(getattr(self,'pending_headers',[]) or [])
        self.pending_headers=[]
        try:
            headers=dict(extra_headers or {})
            compressible=(content_type.startswith('text/') or content_type.startswith('application/json') or content_type.startswith('application/javascript') or content_type.startswith('image/svg+xml'))
            accepts_gzip='gzip' in (self.headers.get('Accept-Encoding') or '').lower()
            if status not in (204,304) and len(raw)>=1024 and compressible:
                headers.setdefault('Vary','Accept-Encoding')
                if accepts_gzip and 'Content-Encoding' not in headers:
                    raw=gzip.compress(raw,compresslevel=6)
                    headers['Content-Encoding']='gzip'
            self.send_response(status)
            self.send_header('Content-Type',content_type)
            self.send_header('Content-Length',str(len(raw)))
            self.send_header('Cache-Control',cache_control)
            self.common_security_headers()
            for k,v in pending_headers:self.send_header(k,v)
            for k,v in headers.items():self.send_header(k,v)
            self.end_headers()
            self.wfile.write(raw)
            return True
        except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError) as exc:
            self._client_disconnected(exc)
            return False
    def send_json(self,obj,status=200,extra_headers=None):
        raw=json.dumps(obj,ensure_ascii=False,default=str).encode()
        return self._send_payload(raw,'application/json; charset=utf-8',status,extra_headers=extra_headers)
    def send_bytes(self,raw,content_type='application/octet-stream',status=200,filename=None):
        headers={'Content-Disposition':f'attachment; filename="{filename}"'} if filename else None
        return self._send_payload(raw,content_type,status,extra_headers=headers)
    def auth_tokens(self):
        c=self.cookies();return c.get('rota_access'),c.get('rota_refresh')
    def request_device_id(self):
        value=(self.headers.get('X-Rota-Device-ID') or '').strip()
        return value if re.fullmatch(r'[A-Za-z0-9_-]{16,128}',value) else None
    def bound_device_id(self):
        return self.cookies().get('rota_device')
    def device_cookie_header(self,device_id,max_age=31536000):
        secure='; Secure' if self.is_secure_request() else ''
        value=device_id if max_age else ''
        return ('Set-Cookie',f'rota_device={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}{secure}')
    def clear_auth_headers(self):
        secure='; Secure' if self.is_secure_request() else ''
        self.pending_headers=[('Set-Cookie',f'rota_access=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{secure}'),('Set-Cookie',f'rota_refresh=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{secure}'),self.device_cookie_header('',0)]
    def set_auth_headers(self,access,refresh,device_id=None):
        secure='; Secure' if self.is_secure_request() else ''
        self.pending_headers=[('Set-Cookie',f'rota_access={access}; Path=/; HttpOnly; SameSite=Lax; Max-Age=3600{secure}'),('Set-Cookie',f'rota_refresh={refresh}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000{secure}')]
        device_id=device_id or self.bound_device_id() or self.request_device_id()
        if device_id:self.pending_headers.append(self.device_cookie_header(device_id))
    def validate_device_binding(self):
        requested=self.request_device_id();bound=self.bound_device_id()
        if bound and requested != bound:
            self.clear_auth_headers()
            return False
        if requested and not bound:
            self.pending_headers=list(getattr(self,'pending_headers',[]) or [])+[self.device_cookie_header(requested)]
        return True
    def refresh(self,refresh):
        if not refresh:return None
        # Refresh tokens are single-use. Requisições paralelas do dashboard podem chegar
        # com o MESMO cookie antigo antes do navegador receber o primeiro Set-Cookie.
        # Reutilizamos por poucos segundos o resultado do primeiro refresh para evitar
        # revogação/corrida de tokens.
        with _AUTH_REFRESH_LOCK:
            now=time.monotonic()
            cached=_REFRESH_RESULT_CACHE.get(refresh)
            if cached and cached[0]>now:
                _,access,new_refresh=cached
                self.set_auth_headers(access,new_refresh)
                return access
            try:
                # O refresh token pode já ter sido consumido mesmo sem a resposta chegar.
                # Por isso não há retry automático desta requisição.
                r=stateless_post(f'{AUTH}/token?grant_type=refresh_token',headers={'apikey':SUPABASE_KEY,'Content-Type':'application/json'},json={'refresh_token':refresh},timeout=SUPABASE_HTTP_TIMEOUT)
            except requests.RequestException as e:
                print(f'[AUTH REFRESH NETWORK ERROR] {type(e).__name__}: {e}')
                raise SupaHTTPError(503,str(e),AUTH_REFRESH_UNAVAILABLE_MESSAGE) from e
            if not r.ok:
                try:
                    payload=r.json()
                    message=payload.get('message') or payload.get('error_description') or payload.get('error') or r.text
                except:
                    payload=r.text[:300]
                    message=r.text
                print('[AUTH REFRESH ERROR]',r.status_code)
                # 400/401/403 representam sessão inválida. Falhas temporárias não devem
                # virar falso logout nem apagar os cookies de autenticação existentes.
                if r.status_code in (400,401,403):return None
                public=AUTH_REFRESH_UNAVAILABLE_MESSAGE if r.status_code>=500 or r.status_code==429 else (message or AUTH_REFRESH_UNAVAILABLE_MESSAGE)
                raise SupaHTTPError(r.status_code,f'Erro Supabase Auth {r.status_code}',public)
            d=r.json();access=d['access_token'];new_refresh=d['refresh_token']
            _REFRESH_RESULT_CACHE[refresh]=(now+_REFRESH_RESULT_TTL,access,new_refresh)
            if len(_REFRESH_RESULT_CACHE)>200:
                for k,v in list(_REFRESH_RESULT_CACHE.items()):
                    if v[0]<=now:_REFRESH_RESULT_CACHE.pop(k,None)
            self.set_auth_headers(access,new_refresh)
            return access
    def current_user(self):
        if not self.validate_device_binding():return None
        access,refresh=self.auth_tokens()
        # The access-token cookie may expire before the Supabase session. If the
        # refresh cookie still exists, renew transparently instead of forcing login.
        if not access and refresh:
            access=self.refresh(refresh)
        if not access:return None
        now=time.monotonic()
        with _AUTH_CACHE_LOCK:
            cached=_AUTH_CACHE.get(access)
            if cached and cached[0]>now:
                self._access=access
                return dict(cached[1])
        def fetch_profile(tok):
            # Evita duas chamadas simultâneas ao Supabase para o mesmo primeiro carregamento.
            with _AUTH_FETCH_LOCK:
                now2=time.monotonic()
                with _AUTH_CACHE_LOCK:
                    c2=_AUTH_CACHE.get(tok)
                    if c2 and c2[0]>now2:
                        return dict(c2[1])
                try:
                    d=Supa.rpc('current_profile',tok)
                    p2=first(d) if isinstance(d,list) else d
                    if p2 and p2.get('active'):
                        with _AUTH_CACHE_LOCK:_AUTH_CACHE[tok]=(now2+_AUTH_CACHE_TTL,dict(p2))
                    return p2
                except SupaHTTPError as e:
                    # Só 401/403 indicam token inválido/sem autorização. Um 5xx é erro
                    # do banco/API e NÃO deve consumir o refresh token nem virar loop.
                    if e.status in (401,403):return None
                    print('[AUTH PROFILE ERROR]',e.status,str(e))
                    raise
        p=fetch_profile(access)
        if not p and refresh:
            old_access=access
            access=self.refresh(refresh)
            if access:
                with _AUTH_CACHE_LOCK:_AUTH_CACHE.pop(old_access,None)
                p=fetch_profile(access)
        if not p or not p.get('active'):return None
        self._access=access
        with _AUTH_CACHE_LOCK:
            _AUTH_CACHE[access]=(now+_AUTH_CACHE_TTL,dict(p))
            if len(_AUTH_CACHE)>500:
                expired=[k for k,v in _AUTH_CACHE.items() if v[0]<=now]
                for k in expired:_AUTH_CACHE.pop(k,None)
        return p
    def require_user(self,roles=None):
        u=self.current_user()
        if not u:self.send_json({'error':'Não autenticado'},401);return None
        if roles and u.get('role') not in roles:self.send_json({'error':'Sem permissão'},403);return None
        mark_user_presence(u.get('id'),self.request_device_id())
        return u
    def token(self):return getattr(self,'_access',None) or self.auth_tokens()[0]
    def do_GET(self):
        p=self.route_path()
        if p.startswith('/api/'):return self.api_get(p)
        return self.static(p)
    def do_POST(self):return self.api_write('POST',self.route_path()) if self.route_path().startswith('/api/') else self.send_error(404)
    def do_PUT(self):return self.api_write('PUT',self.route_path()) if self.route_path().startswith('/api/') else self.send_error(404)
    def do_DELETE(self):return self.api_write('DELETE',self.route_path()) if self.route_path().startswith('/api/') else self.send_error(404)

    def api_get(self,path):
        try:
            if path=='/api/health':return self.send_json({'ok':True,'build':BUILD_ID,'listen':f'{HOST}:{PORT}','render':IS_RENDER,'external_url':os.environ.get('RENDER_EXTERNAL_URL','')})
            if path=='/api/setup-status':
                result=edge('setup-status')
                # Uma resposta antiga ou incompleta não habilita o primeiro acesso.
                return self.send_json({'needs_setup':result.get('setup_enabled') is True and result.get('needs_setup') is True})
            if path=='/api/me':return self.send_json({'user':self.current_user()})
            if path.startswith('/api/cep/'):
                # Consulta pública de CEP: apenas dados postais públicos, sem viagem ao Supabase.
                # O restante da API continua exigindo autenticação normalmente.
                cep=clean_cep(path.rsplit('/',1)[-1])
                if len(cep)!=8:
                    return self.send_json({'error':'CEP deve ter 8 dígitos'},400)
                return self.send_json(viacep_lookup(cep))
            u=self.require_user();
            if not u:return
            if path=='/api/presence':return self.send_json({'ok':True,'online':True,'expires_in':_USER_PRESENCE_TTL})
            t=self.token();role=u['role'];q=self.query()
            if re.fullmatch(r'/api/pickup-history(?:/[0-9]+)?',path):
                if role not in ('commercial','driver'):return self.send_json({'error':'Sem permissão'},403)
                return self.send_json({'items':pickup_history(t,u,int(path.split('/')[3]) if path.count('/')==3 else None)})
            if re.fullmatch(r'/api/pickup-postal/[0-9]{8}',path):
                if role!='commercial':return self.send_json({'error':'Sem permissão'},403)
                cep=path.rsplit('/',1)[1]
                postal=viacep_lookup(cep)
                coords=_brasilapi_cep_coords(cep)
                return self.send_json({**postal,'lat':coords[0] if coords else None,'lng':coords[1] if coords else None})
            if path=='/api/settings':
                if role!='admin':return self.send_json({'error':'Sem permissão'},403)
                return self.send_json(first(Supa.get('settings',t,{'id':'eq.1','select':'*'})))
            if path=='/api/users':
                if role!='admin':return self.send_json({'error':'Sem permissão'},403)
                rows=Supa.get('profiles',t,{'select':'*','order':'active.desc,name.asc'})
                return self.send_json({'items':[
                    {
                        **row,
                        'last_seen_at':user_last_activity(row.get('id')) or row.get('last_seen_at'),
                        'online':bool(row.get('active') and user_is_online(row.get('id'))),
                    }
                    for row in rows
                ]})
            if path=='/api/drivers':
                if role not in ('admin','commercial_manager'):return self.send_json({'error':'Sem permissão'},403)
                return self.send_json({'items':Supa.get('profiles',t,{'role':'eq.driver','active':'eq.true','select':'*','order':'name.asc'})})
            if path=='/api/commercials':
                if role not in ('admin','commercial_manager'):return self.send_json({'error':'Sem permissão'},403)
                return self.send_json({'items':Supa.get('profiles',t,{'role':'eq.commercial','active':'eq.true','select':'id,name,username,active','order':'name.asc'})})
            if path=='/api/pevs':
                if role not in ('admin','commercial_manager','commercial'):return self.send_json({'error':'Sem permissão'},403)
                params={'select':'*,profiles!pevs_commercial_owner_id_fkey(id,name)','order':'favorite.desc,name.asc'}
                if q.get('trash',['0'])[0]=='1':
                    if role!='admin':return self.send_json({'error':'Sem permissão'},403)
                    params['deleted_at']='not.is.null'
                else:params.update({'deleted_at':'is.null','active':'eq.true'})
                rows=Supa.get('pevs',t,params);items=[]
                for x in rows:
                    owner=x.pop('profiles',{}) or {};items.append({**x,'commercial_owner_name':owner.get('name','')})
                return self.send_json({'items':items})
            if path=='/api/requests':
                if role not in ('admin','commercial_manager','commercial'):return self.send_json({'error':'Sem permissão'},403)
                params={'select':'*,pevs(name,street,number,district,city,state,cep,contact_name,contact_role,phone),profiles!scheduling_requests_requested_by_fkey(name),routes(name)','order':'requested_date.asc,id.desc'}
                if role=='commercial':params['requested_by']=f'eq.{u["id"]}'
                if q.get('status'):params['status']=f'eq.{q["status"][0]}'
                else:params['status']='neq.cancelled'
                rows=Supa.get('scheduling_requests',t,params);items=[]
                for x in rows:
                    p=at_pickup(x.pop('pevs',{}) or {},x.get('pickup_address'));pr=x.pop('profiles',{}) or {};r=x.pop('routes',{}) or {};items.append({**x,**{k:p.get(k) for k in ['street','number','district','city','state','cep','contact_name','contact_role','phone']},'pev_name':p.get('name'),'requested_by_name':pr.get('name'),'route_name':r.get('name')})
                return self.send_json({'items':items})
            if path=='/api/agenda':
                if role!='commercial':return self.send_json({'error':'Sem permissão'},403)
                date_from=(q.get('from') or [''])[0].strip()
                date_to=(q.get('to') or [''])[0].strip()
                try:
                    d1=datetime.strptime(date_from,'%Y-%m-%d').date()
                    d2=datetime.strptime(date_to,'%Y-%m-%d').date()
                    if d1.isoformat()!=date_from or d2.isoformat()!=date_to:raise ValueError()
                except ValueError:
                    return self.send_json({'error':'Informe as datas inicial e final válidas'},400)
                if d1>d2:return self.send_json({'error':'A data inicial não pode ser maior que a final'},400)
                if (d2-d1).days>366:return self.send_json({'error':'Selecione um período de até 367 dias'},400)
                return self.send_json({'items':commercial_agenda_items(t,u['id'],date_from,date_to)})
            if path=='/api/production-weighings':
                if role!='production':return self.send_json({'error':'Sem permissão'},403)
                return self.send_json({'items':production_weighing_items(t)})
            if path=='/api/routes':
                if role not in ('admin','commercial_manager','driver','quality'):return self.send_json({'error':'Sem permissão'},403)
                params={'select':'*,profiles!routes_driver_id_fkey(name),route_stops(id,status)','order':'route_date.desc,id.desc'}
                if role=='driver':params['driver_id']=f'eq.{u["id"]}'
                if role=='quality':params['status']='eq.finished'
                if q.get('date'):params['route_date']=f'eq.{q["date"][0]}'
                rows=Supa.get('routes',t,params);items=[]
                for x in rows:
                    pr=x.pop('profiles',{}) or {};st=x.pop('route_stops',[]) or [];x.pop('origin_json',None);items.append({**x,'driver_name':pr.get('name',''),'completed_stops':sum(1 for z in st if z['status'] in ('completed','failed','skipped')),'total_stops':len(st)})
                return self.send_json({'items':items})
            if path.startswith('/api/routes/') and len(path.strip('/').split('/'))==3:
                if role not in ('admin','commercial_manager','driver','quality'):return self.send_json({'error':'Sem permissão'},403)
                rid=int(path.rsplit('/',1)[-1])
                if role=='quality':
                    finished=first(Supa.get('routes',t,{'id':f'eq.{rid}','status':'eq.finished','select':'id'}))
                    if not finished:return self.send_json({'error':'Rota finalizada não encontrada'},404)
                r=get_route_full(t,rid)
                if not r:return self.send_json({'error':'Rota não encontrada'},404)
                if role=='driver' and r['driver_id']!=u['id']:return self.send_json({'error':'Sem permissão'},403)
                return self.send_json(r)
            if path=='/api/reports/collections/context':
                if role not in ('admin','commercial_manager','quality'):return self.send_json({'error':'Sem permissão'},403)
                commercials=Supa.get('profiles',t,{'role':'eq.commercial','active':'eq.true','select':'id,name','order':'name.asc'})
                pevs=Supa.get('pevs',t,{'deleted_at':'is.null','active':'eq.true','select':'id,commercial_owner_id'})
                return self.send_json({'commercials':commercials or [],'pevs':pevs or []})
            if path in ('/api/reports/collections','/api/reports/collections/pdf','/api/reports/collections/xlsx'):
                if role not in ('admin','commercial_manager','commercial','quality'):return self.send_json({'error':'Sem permissão'},403)
                date_from=(q.get('from') or [''])[0].strip();date_to=(q.get('to') or [''])[0].strip()
                if not date_from or not date_to:return self.send_json({'error':'Informe o período do relatório'},400)
                try:
                    d1=datetime.strptime(date_from,'%Y-%m-%d').date();d2=datetime.strptime(date_to,'%Y-%m-%d').date()
                except ValueError:return self.send_json({'error':'Período inválido'},400)
                if d1>d2:return self.send_json({'error':'A data inicial não pode ser maior que a final'},400)
                if (d2-d1).days>366:return self.send_json({'error':'O período máximo do relatório é de 367 dias'},400)
                items=collection_report_items(t,date_from,date_to)
                if role=='quality':items=[item for item in items if item.get('route_status')!='draft']
                requested_commercial=(q.get('commercial') or ['all'])[0]
                effective_commercial=requested_commercial if role in ('admin','commercial_manager','quality') else str(u['id'])
                # O isolamento do Comercial ocorre no servidor. Alterar a query ou
                # chamar a API diretamente nunca libera registros de outra carteira.
                if role=='commercial':items=filter_collection_report(items,commercial=effective_commercial)
                if path.endswith('/pdf') or path.endswith('/xlsx'):
                    commercial_name=u.get('name','') if role=='commercial' else ''
                    portfolio=commercial_portfolio_summary(t) if role in ('admin','commercial_manager','quality') else {}
                    if role in ('admin','commercial_manager','quality') and effective_commercial!='all': commercial_name=(portfolio.get(str(effective_commercial)) or {}).get('name','')
                    filters={'status':(q.get('status') or ['all'])[0],'service_type':(q.get('service_type') or ['all'])[0],'q':(q.get('q') or [''])[0],'pev':(q.get('pev') or ['all'])[0],'route':(q.get('route') or ['all'])[0],'commercial':effective_commercial,'commercial_name':commercial_name,'show_comparison':role in ('admin','commercial_manager','quality'),'portfolio':portfolio}
                    items=filter_collection_report(items,filters['status'],filters['service_type'],filters['q'],filters['pev'],filters['route'],filters['commercial'])
                    if path.endswith('/pdf'):
                        raw=build_collections_pdf(items,date_from,date_to,filters)
                        return self.send_bytes(raw,'application/pdf',filename=f'relatorio-coletas-entregas-{date_from}-a-{date_to}.pdf')
                    raw=build_collections_xlsx(items,date_from,date_to,filters)
                    return self.send_bytes(raw,'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',filename=f'relatorio-coletas-entregas-{date_from}-a-{date_to}.xlsx')
                return self.send_json({'items':items})
            if path in ('/api/dashboard','/api/dashboard-pending'):
                if role not in ('admin','commercial_manager'):return self.send_json({'error':'Sem permissão'},403)
                data=Supa.rpc('dashboard_summary',t) or {}
                return self.send_json(data)
            if path.startswith('/api/backup'):
                import operations
                return operations.backup_endpoint(self,path,u,t,q)
            return self.send_json({'error':'Endpoint não encontrado'},404)
        except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError) as e:
            self._client_disconnected(e)
            return
        except SupaHTTPError as e:
            print(f'[API ERROR] GET {path}: SupaHTTPError {e.status}: {e}')
            status=e.status if 400<=e.status<=599 else 502
            return self.send_json({'error':e.public_message},status)
        except Exception as e:
            print(f'[API ERROR] GET {path}: {type(e).__name__}: {e}')
            return self.send_json({'error':str(e)},400)

    def api_write(self,method,path):
        try:data=self.read_json()
        except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError) as e:
            self._client_disconnected(e)
            return
        except Exception as e:return self.send_json({'error':f'JSON inválido: {e}'},400)
        try:
            if path=='/api/evidence-sync/retry' and method=='POST':
                u=self.require_user(('admin',))
                if not u:return
                import server_sharepoint
                return self.send_json(server_sharepoint.retry_pending(self.token(),limit=3,reset_errors=True))
            if path=='/api/setup' and method=='POST':return self.send_json(edge('setup',data),201)
            if path=='/api/login' and method=='POST':
                d=edge('login',data);device_id=self.request_device_id();self.set_auth_headers(d['access_token'],d['refresh_token'],device_id);mark_user_presence(d['user'].get('id'),device_id);return self.send_json({'user':d['user']})
            if path=='/api/logout' and method=='POST':
                access,_=self.auth_tokens()
                if access:
                    # O escopo padrão do Supabase é global. Isso encerrava o mesmo
                    # usuário em todos os celulares. Local revoga só esta sessão.
                    try: stateless_post(f'{AUTH}/logout?scope=local',headers={'apikey':SUPABASE_KEY,'Authorization':f'Bearer {access}'},timeout=10)
                    except: pass
                clear_device_presence(self.request_device_id());self.clear_auth_headers();return self.send_json({'ok':True})
            u=self.require_user();
            if not u:return
            t=self.token();role=u['role']
            if path=='/api/change-password' and method=='POST':
                edge('change-own-password',data,t)
                with _AUTH_CACHE_LOCK:_AUTH_CACHE.pop(t,None)
                return self.send_json({'ok':True})
            if role=='quality':return self.send_json({'error':'Perfil Qualidade permite somente consulta'},403)
            if path=='/api/users' and method=='POST':
                if role!='admin':return self.send_json({'error':'Sem permissão'},403)
                d=edge('create-user',data,t);return self.send_json(d,201)
            if path.startswith('/api/users/'):
                uid=path.strip('/').split('/')[2]
                if role!='admin':return self.send_json({'error':'Sem permissão'},403)
                if path.endswith('/reset-password') and method=='POST':edge('reset-password',{'user_id':uid,'password':data.get('password')},t);return self.send_json({'ok':True})
                if method=='PUT':
                    old=first(Supa.get('profiles',t,{'id':f'eq.{uid}','select':'*'}));
                    if not old:return self.send_json({'error':'Usuário não encontrado'},404)
                    upd={k:data[k] for k in ['name','role','phone','active'] if k in data};
                    if uid==u['id'] and upd.get('active') is False:return self.send_json({'error':'Você não pode desativar sua própria conta'},400)
                    if uid==u['id'] and 'role' in upd and upd['role']!='admin':return self.send_json({'error':'Você não pode remover seu próprio perfil de Administrador'},400)
                    if old['role']=='admin' and (upd.get('active') is False or ('role' in upd and upd['role']!='admin')):
                        admins=Supa.get('profiles',t,{'role':'eq.admin','active':'eq.true','select':'id'});
                        if len(admins)<=1:return self.send_json({'error':'Não é possível remover ou desativar o último administrador'},400)
                    if old['role']=='driver' and upd.get('active') is False:
                        active=Supa.get('routes',t,{'driver_id':f'eq.{uid}','status':'eq.in_progress','select':'id'});
                        if active:return self.send_json({'error':'Este motorista possui rota em andamento'},409)
                    Supa.update('profiles',t,{'id':f'eq.{uid}'},upd);audit(t,u,'update','user',uid,'Usuário alterado',old,upd);return self.send_json({'ok':True})
                if method=='DELETE':
                    if role!='admin':return self.send_json({'error':'Sem permissão'},403)
                    result=Supa.rpc('delete_user_force',t,{'p_user_id':uid});return self.send_json(result or {'ok':True})
            if path=='/api/pevs' and method=='POST':
                if role not in ('admin','commercial','commercial_manager'):return self.send_json({'error':'Sem permissão'},403)
                pev_data=dict(data)
                drum_installed=pev_data.pop('drum_installed',None)
                for temporary_field in ('service_start','service_end','notes','internal_notes'):pev_data.pop(temporary_field,None)
                prepared_geo=None
                if role=='commercial_manager' and not (pev_data.get('lat') and pev_data.get('lng')):
                    try:
                        prepared_geo=geocode_address_detailed(pev_data)
                        pev_data.update({
                            'lat':prepared_geo['lat'],
                            'lng':prepared_geo['lng'],
                            'location_confirmed':bool(prepared_geo.get('confirmed')),
                        })
                    except Exception as e:print('[PEV GEOCODE WARNING]',e)
                print(f'[PEV SAVE] build={BUILD_ID} via rpc/save_pev')
                row=Supa.rpc('save_pev',t,{'p_id':None,'p_data':pev_data})
                new_id=row.get('id') if isinstance(row,dict) else None;geo=None
                if new_id:
                    if role=='commercial_manager':
                        if prepared_geo:
                            geo={'id':new_id,**prepared_geo,'updated':True}
                        elif pev_data.get('lat') and pev_data.get('lng'):
                            geo={'id':new_id,'lat':float(pev_data['lat']),'lng':float(pev_data['lng']),'updated':False,'confirmed':True,'source':'existing'}
                    else:
                        try:
                            saved=first(Supa.get('pevs',t,{'id':f'eq.{new_id}','select':'*'}));geo=geocode_pev_and_persist(t,saved) if saved else None
                        except Exception as e: print('[PEV GEOCODE WARNING]',e)
                if new_id and role=='admin' and isinstance(drum_installed,bool):
                    Supa.rpc('set_pev_drum_status',t,{'p_pev_id':new_id,'p_installed':drum_installed})
                return self.send_json({'id':new_id,'geocode':geo},201)
            if path=='/api/pevs/geocode-missing' and method=='POST':
                if role!='admin':return self.send_json({'error':'Sem permissão'},403)
                rows=Supa.get('pevs',t,{'active':'eq.true','deleted_at':'is.null','select':'*','order':'id.asc'});updated=[];failed=[]
                for pev in rows:
                    if pev.get('lat') is not None and pev.get('lng') is not None and pev.get('location_confirmed'): continue
                    try: updated.append(geocode_pev_and_persist(t,pev,force=True))
                    except Exception as e: failed.append({'id':pev.get('id'),'name':pev.get('name',''),'error':str(e)})
                audit(t,u,'geocode','pev',None,'Coordenadas/localizações pendentes atualizadas',None,None,{'updated':len(updated),'failed':len(failed)})
                return self.send_json({'ok':True,'updated':updated,'failed':failed})
            if path.startswith('/api/pevs/'):
                pid=int(path.strip('/').split('/')[2])
                if path.endswith('/confirm-location') and method=='POST':
                    if role!='admin':return self.send_json({'error':'Sem permissão'},403)
                    row=first(Supa.get('pevs',t,{'id':f'eq.{pid}','select':'id,lat,lng'}))
                    if not row or row.get('lat') is None or row.get('lng') is None:return self.send_json({'error':'PEV sem coordenadas para confirmar'},409)
                    Supa.update('pevs',t,{'id':f'eq.{pid}'},{'location_confirmed':True})
                    audit(t,u,'confirm_location','pev',pid,'Entrada do PEV confirmada manualmente')
                    return self.send_json({'ok':True})
                if role not in ('admin','commercial'):return self.send_json({'error':'Sem permissão'},403)
                old=first(Supa.get('pevs',t,{'id':f'eq.{pid}','select':'*'}));
                if not old:return self.send_json({'error':'PEV não encontrado'},404)
                if path.endswith('/restore') and method=='POST':
                    if role!='admin':return self.send_json({'error':'Sem permissão'},403)
                    Supa.update('pevs',t,{'id':f'eq.{pid}'},{'active':True,'deleted_at':None,'deleted_by':None});audit(t,u,'restore','pev',pid,'PEV restaurado');return self.send_json({'ok':True})
                if method=='PUT':
                    pev_data=dict(data)
                    drum_installed=pev_data.pop('drum_installed',None)
                    for temporary_field in ('service_start','service_end','notes','internal_notes'):pev_data.pop(temporary_field,None)
                    print(f'[PEV SAVE] build={BUILD_ID} via rpc/save_pev update id={pid}')
                    Supa.rpc('save_pev',t,{'p_id':pid,'p_data':pev_data});geo=None
                    try:
                        saved=first(Supa.get('pevs',t,{'id':f'eq.{pid}','select':'*'}));geo=geocode_pev_and_persist(t,saved,force=not (pev_data.get('lat') and pev_data.get('lng'))) if saved else None
                    except Exception as e: print('[PEV GEOCODE WARNING]',e)
                    if role=='admin' and isinstance(drum_installed,bool):
                        Supa.rpc('set_pev_drum_status',t,{'p_pev_id':pid,'p_installed':drum_installed})
                    return self.send_json({'ok':True,'geocode':geo})
                if method=='DELETE':
                    reason=str(data.get('reason','')).strip()
                    if not reason:return self.send_json({'error':'Informe o motivo da exclusão'},400)
                    Supa.update('pevs',t,{'id':f'eq.{pid}'},{'active':False,'deleted_at':now_iso(),'deleted_by':u['id']});audit(t,u,'archive','pev',pid,f'PEV {old["name"]} enviado para lixeira',old,None,{'reason':reason});return self.send_json({'ok':True,'archived':True})
            if path=='/api/requests' and method=='POST':
                if role not in ('admin','commercial'):return self.send_json({'error':'Sem permissão'},403)
                item={'pev_id':int(data.get('pev_id') or 0),'requested_by':u['id'],'requested_date':data.get('requested_date'),'window_start':data.get('window_start') or None,'window_end':data.get('window_end') or None,'exact_time':data.get('exact_time') or None,'priority':data.get('priority') or 'normal','notes':data.get('notes') or '','internal_notes':data.get('internal_notes') or '','status':'pending'}
                if not item['pev_id'] or not item['requested_date']:return self.send_json({'error':'Informe PEV e data'},400)
                pev=first(Supa.get('pevs',t,{'id':f'eq.{item["pev_id"]}','select':'id,requires_pickup_address','active':'eq.true','deleted_at':'is.null'}))
                if not pev:return self.send_json({'error':'PEV indisponível'},400)
                address=pickup_for_request(pev,data)
                if address:item['pickup_address']=address
                row=Supa.insert('scheduling_requests',t,item)[0];audit(t,u,'create','request',row['id'],'Solicitação criada',None,row);return self.send_json({'id':row['id']},201)
            if path.startswith('/api/requests/'):
                rid=int(path.strip('/').split('/')[2]);old=first(Supa.get('scheduling_requests',t,{'id':f'eq.{rid}','select':'*'}));
                if not old:return self.send_json({'error':'Solicitação não encontrada'},404)
                if method=='PUT':
                    if role not in ('admin','commercial'):return self.send_json({'error':'Sem permissão'},403)
                    if role=='commercial' and (old['requested_by']!=u['id'] or old['status']!='pending'):return self.send_json({'error':'Você só pode alterar solicitações próprias e pendentes'},403)
                    upd={k:(data.get(k) or None if k in ['window_start','window_end','exact_time'] else data.get(k)) for k in ['requested_date','window_start','window_end','exact_time','priority','notes','internal_notes'] if k in data};Supa.update('scheduling_requests',t,{'id':f'eq.{rid}'},upd);audit(t,u,'update','request',rid,'Solicitação alterada',old,upd);return self.send_json({'ok':True})
                if method=='DELETE':
                    if role not in ('admin','commercial','commercial_manager'):return self.send_json({'error':'Sem permissão'},403)
                    if role=='commercial' and old.get('requested_by')!=u['id']:return self.send_json({'error':'Você só pode excluir suas próprias solicitações'},403)
                    if role!='admin' and (old.get('route_id') is not None or old.get('status')!='pending'):
                        return self.send_json({'error':'Somente solicitações pendentes e ainda não vinculadas a uma rota podem ser excluídas'},409)
                    audit(t,u,'delete','request',rid,'Solicitação excluída definitivamente',old,None,{'admin_force':role=='admin'})
                    deleted=Supa.delete('scheduling_requests',t,{'id':f'eq.{rid}'})
                    if not deleted:return self.send_json({'error':'Não foi possível excluir a solicitação'},409)
                    return self.send_json({'ok':True})
            if path=='/api/optimize' and method=='POST':
                if role!='admin':return self.send_json({'error':'Sem permissão'},403)
                ids=[int(x) for x in (data.get('pev_ids') or data.get('stop_ids') or [])]
                if not ids:return self.send_json({'error':'Selecione pelo menos um PEV'},400)
                meta,items,locations=planning_locations(t,ids,data.get('stops'))
                origin=settings_origin(t)
                dist,dur,source=osrm_matrix([(origin['lat'],origin['lng']),*locations])
                legacy_pri=data.get('priorities') or {}
                pri={i:m.get('priority') or legacy_pri.get(str(p['id'])) or p.get('default_priority','normal') for i,(p,m) in enumerate(zip(items,meta),1)}
                exact={i:m['exact_time'] for i,m in enumerate(meta,1) if m.get('exact_time')}
                windows={i:(m.get('window_start'),m.get('window_end')) for i,m in enumerate(meta,1)}
                order,warnings=optimize_order_with_exact_times(dist,dur,pri,exact,hhmm_to_minutes(data.get('start_time')),data.get('mode','best'),windows,data.get('service_minutes',10));prev=0;totald=totalt=0;st=[]
                for seq,idx in enumerate(order,1):
                    p=items[idx-1];m=meta[idx-1];d=dist[prev][idx] or 0;du=dur[prev][idx] or 0;totald+=d;totalt+=du;prev=idx;st.append({**p,'pev':p,'pev_id':p['id'],'sequence':seq,'priority':m.get('priority') or legacy_pri.get(str(p['id'])) or legacy_pri.get(p['id']) or p.get('default_priority','normal'),'service_type':validated_service_type(m.get('service_type')),'window_start':m.get('window_start') or '','window_end':m.get('window_end') or '','exact_time':m.get('exact_time') or '','request_id':m.get('request_id'),'distance_m':d,'duration_s':du})
                return self.send_json({'origin':origin,'stops':st,'total_distance_m':totald,'total_duration_s':totalt,'source':source,'schedule_warnings':warnings,'unconfirmed_pevs':[p['name'] for p in items if not p.get('location_confirmed')]})
            if path=='/api/routes' and method=='POST':
                if role!='admin':return self.send_json({'error':'Sem permissão'},403)
                driver=str(data.get('driver_id',''));date=data.get('route_date')
                if not driver or not date:return self.send_json({'error':'Informe data e motorista'},400)
                o=data.get('origin') or settings_origin(t)
                stops=[]
                for i,st in enumerate(data.get('stops') or [],1):
                    stops.append({
                        'pev_id':int(st['pev_id']),'request_id':st.get('request_id') or None,'sequence':i,
                        'priority':st.get('priority','normal'),'service_type':validated_service_type(st.get('service_type')),'window_start':st.get('window_start') or None,
                        'window_end':st.get('window_end') or None,'exact_time':st.get('exact_time') or None,
                        'distance_m':st.get('distance_m') or 0,'duration_s':st.get('duration_s') or 0
                    })
                payload={
                    'name':data.get('name') or f'Rota {date}','route_date':date,'driver_id':driver,
                    'return_origin':False,'origin':o,
                    'total_distance_m':data.get('total_distance_m') or 0,'total_duration_s':data.get('total_duration_s') or 0,
                    'stops':stops
                }
                made=Supa.rpc('create_route_atomic',t,{'p_data':payload});rid=int(made['id'])
                return self.send_json(get_route_full(t,rid),201)
            if path.startswith('/api/routes/'):
                parts=path.strip('/').split('/');rid=int(parts[2]);action=parts[3] if len(parts)>3 else None
                if action=='reorder' and method=='POST':
                    if role not in ('admin','driver'):return self.send_json({'error':'Sem permissão'},403)
                    import operations
                    return self.send_json(operations.reorder_route(t,u,rid,data))
                if action=='release' and method=='POST':
                    if role!='admin':return self.send_json({'error':'Sem permissão'},403)
                    changed=Supa.update('routes',t,{'id':f'eq.{rid}','status':'eq.draft'},{'status':'released','released_at':now_iso(),'released_by':u['id']})
                    if not changed:return self.send_json({'error':'A rota não está mais em rascunho'},409)
                    audit(t,u,'release','route',rid,'Rota liberada para motorista');return self.send_json(get_route_full(t,rid))
                if action=='start' and method=='POST':
                    if role!='driver':return self.send_json({'error':'Sem permissão'},403)
                    r=get_route_full(t,rid)
                    if not r or r['driver_id']!=u['id'] or r['status']!='released':return self.send_json({'error':'Rota não disponível para início'},409)
                    Supa.update('routes',t,{'id':f'eq.{rid}'},{'status':'in_progress','started_at':now_iso(),'started_lat':data.get('lat'),'started_lng':data.get('lng')})
                    try:
                        warnings=reorder_route_for_exact_times(t,rid,data.get('lat'),data.get('lng'),data.get('local_time',''))
                    except Exception as reorder_error:
                        print('[ROUTE START REORDER WARNING]',reorder_error);warnings=['Rota iniciada. Não foi possível recalcular a ordem automaticamente; mantenha a sequência planejada.']
                    audit(t,u,'start','route',rid,'Motorista iniciou a rota',None,None,{'schedule_warnings':warnings});x=get_route_full(t,rid);x['schedule_warnings']=warnings;return self.send_json(x)
                if action=='recalculate' and method=='POST':
                    if role!='driver':return self.send_json({'error':'Sem permissão'},403)
                    if data.get('lat') is None or data.get('lng') is None:return self.send_json({'error':'Localização atual necessária'},400)
                    warnings=reorder_route_for_exact_times(t,rid,data.get('lat'),data.get('lng'),data.get('local_time',''));audit(t,u,'recalculate','route',rid,'Rota restante recalculada',None,None,{'schedule_warnings':warnings});x=get_route_full(t,rid);x['schedule_warnings']=warnings;return self.send_json(x)
                if action=='finish' and method=='POST':
                    if role!='driver':return self.send_json({'error':'Sem permissão'},403)
                    r=try_auto_finish_route(t,u,rid,data.get('lat'),data.get('lng'))
                    if r.get('status')!='finished':
                        pending=[s for s in r.get('stops',[]) if s.get('status') in ('pending','arrived')]
                        missing=[]
                        weighed={int(w.get('stop_id')) for w in r.get('weighings',[]) if w.get('stop_id') is not None}
                        for st in r.get('stops',[]):
                            if st.get('status')=='completed' and st.get('service_type')=='collection' and int(st.get('id')) not in weighed: missing.append(st)
                        if pending:return self.send_json({'error':'Ainda existem paradas pendentes. O Administrador deve resolvê-las antes da pesagem.'},409)
                        if missing:return self.send_json({'error':'Aguarde a Produção registrar o peso e a foto das coletas realizadas.'},409)
                        return self.send_json({'error':'A rota será finalizada automaticamente quando todos os requisitos forem concluídos.'},409)
                    return self.send_json(r)
                if method=='DELETE' and action is None:
                    if role!='admin':return self.send_json({'error':'Sem permissão'},403)
                    reason=str(data.get('reason','')).strip()
                    result=Supa.rpc('delete_route_atomic',t,{'p_route_id':rid,'p_reason':reason})
                    return self.send_json(result or {'ok':True})
            if path.startswith('/api/stops/') and method=='POST':
                parts=path.strip('/').split('/');sid=int(parts[2]);action=parts[3]
                stop=first(Supa.get('route_stops',t,{'id':f'eq.{sid}','select':'id,route_id,pev_id,status,service_type,pevs(requires_pickup_address)'}))
                if not stop:return self.send_json({'error':'Parada não encontrada'},404)
                route_id=int(stop['route_id'])
                collection_only=bool((stop.get('pevs') or {}).get('requires_pickup_address'))
                if action=='evidence':
                    if role!='driver':return self.send_json({'error':'Sem permissão'},403)
                    if stop.get('status') not in ('pending','arrived'):return self.send_json({'error':'Esta parada já foi encerrada'},409)
                    route=first(Supa.get('routes',t,{'id':f'eq.{route_id}','select':'id,status,driver_id','limit':'1'}))
                    if not route or route.get('status')!='in_progress' or route.get('driver_id')!=u['id']:return self.send_json({'error':'Esta rota não está disponível para registrar fotos'},409)
                    evtype=str(data.get('evidence_type') or '')
                    if evtype=='drum' and collection_only:return self.send_json({'error':'Esta coleta não usa tambor'},400)
                    if evtype not in ('stop_location','drum'):return self.send_json({'error':'Tipo de evidência inválido para esta parada'},400)
                    existing=Supa.get('route_evidences',t,{'stop_id':f'eq.{sid}','evidence_type':f'eq.{evtype}','select':'id','limit':'1'})
                    if existing:return self.send_json({'error':'Esta foto obrigatória já foi registrada'},409)
                    storage_path=upload_evidence(t,data.get('image_data'),f'rota-{route_id}/pev-{stop["pev_id"]}/{evtype}')
                    ev=first(Supa.insert('route_evidences',t,{'route_id':route_id,'stop_id':sid,'pev_id':stop['pev_id'],'evidence_type':evtype,'storage_path':storage_path,'created_by':u['id']}))
                    finalize_evidence_upload(t,ev,data.get('image_data'),f'rota-{route_id}/pev-{stop["pev_id"]}/{evtype}')
                    audit(t,u,'evidence','stop',sid,'Evidência fotográfica registrada',None,None,{'evidence_type':evtype,'storage_path':storage_path})
                    return self.send_json({'ok':True,'evidence':ev})
                if action=='admin-resolve':
                    if role!='admin':return self.send_json({'error':'Sem permissão'},403)
                    if stop.get('status') not in ('pending','arrived'):return self.send_json({'error':'Esta parada já foi resolvida'},409)
                    resolution=data.get('resolution')
                    if resolution not in ('completed','failed'):return self.send_json({'error':'Informe realizada ou não realizada'},400)
                    upd={'status':resolution,'completed_at':now_iso(),'driver_note':data.get('note') or ''}
                    if resolution=='failed':upd['failure_reason']=data.get('reason') or 'Resolvida pelo Administrador'
                    Supa.update('route_stops',t,{'id':f'eq.{sid}'},upd)
                    audit(t,u,'admin_resolve','stop',sid,'Administrador resolveu parada pendente',None,upd,{'route_id':route_id})
                    return self.send_json(try_auto_finish_route(t,u,route_id))
                if role!='driver':return self.send_json({'error':'Sem permissão'},403)
                if action not in ('arrive','complete','fail'):return self.send_json({'error':'Ação inválida'},400)
                if action in ('complete','fail'):
                    evidences=Supa.get('route_evidences',t,{'stop_id':f'eq.{sid}','evidence_type':'in.(stop_location,drum)','select':'evidence_type'}) or []
                    present={item.get('evidence_type') for item in evidences}
                    missing=[]
                    if 'stop_location' not in present:missing.append('foto do local')
                    if not collection_only and 'drum' not in present:missing.append('foto do tambor')
                    if missing:return self.send_json({'error':f'Adicione a {" e a ".join(missing)} antes de encerrar esta parada'},409)
                result=Supa.rpc('update_stop_atomic',t,{'p_stop_id':sid,'p_action':action,'p_data':data})
                return self.send_json(try_auto_finish_route(t,u,int(result['route_id']),data.get('lat'),data.get('lng')))
            if path.startswith('/api/routes/') and path.endswith('/weighings') and method=='POST':
                rid=int(path.strip('/').split('/')[2])
                if role!='production':return self.send_json({'error':'Sem permissão'},403)
                stop_id=int(data.get('stop_id') or 0);weight=num(data.get('weight_kg'))
                if not weight or weight<=0:return self.send_json({'error':'Informe um peso válido'},400)
                stop=first(Supa.get('route_stops',t,{'id':f'eq.{stop_id}','route_id':f'eq.{rid}','select':'id,route_id,pev_id,status,service_type'}))
                if not stop or stop.get('status')!='completed' or stop.get('service_type')!='collection':return self.send_json({'error':'Esta coleta não está liberada para pesagem'},409)
                if Supa.get('route_weighings',t,{'stop_id':f'eq.{stop_id}','select':'id','limit':'1'}):return self.send_json({'error':'Esta coleta já possui pesagem'},409)
                storage_path=upload_evidence(t,data.get('image_data'),f'rota-{rid}/pev-{stop["pev_id"]}/weighing_scale')
                ev=first(Supa.insert('route_evidences',t,{'route_id':rid,'stop_id':stop_id,'pev_id':stop['pev_id'],'evidence_type':'weighing_scale','storage_path':storage_path,'created_by':u['id']}))
                finalize_evidence_upload(t,ev,data.get('image_data'),f'rota-{rid}/pev-{stop["pev_id"]}/weighing_scale')
                Supa.insert('route_weighings',t,{'route_id':rid,'stop_id':stop_id,'pev_id':stop['pev_id'],'weight_kg':weight,'evidence_id':ev['id'],'created_by':u['id']})
                audit(t,u,'weighing','route',rid,f'Pesagem registrada: {weight:.3f} kg',None,None,{'stop_id':stop_id,'pev_id':stop['pev_id'],'weight_kg':weight})
                remaining=production_weighing_items(t)
                route_remaining=sum(1 for item in remaining if int(item.get('route_id') or 0)==rid)
                return self.send_json({'ok':True,'finished':route_remaining==0,'remaining':route_remaining})
            if path.startswith('/api/routes/') and path.endswith('/location') and method=='POST':
                rid=int(path.strip('/').split('/')[2])
                if role!='driver':return self.send_json({'error':'Sem permissão'},403)
                if data.get('lat') is None or data.get('lng') is None:return self.send_json({'error':'Localização inválida'},400)
                Supa.insert('driver_location_updates',t,{'route_id':rid,'driver_id':u['id'],'lat':data.get('lat'),'lng':data.get('lng'),'accuracy_m':data.get('accuracy')})
                return self.send_json({'ok':True})
            if path=='/api/settings' and method=='PUT':
                if role!='admin':return self.send_json({'error':'Sem permissão'},403)
                old=first(Supa.get('settings',t,{'id':'eq.1','select':'*'}));upd={k:data.get(k) for k in ['company_name','origin_name','origin_mode','origin_cep','origin_street','origin_number','origin_complement','origin_district','origin_city','origin_state']};upd['origin_lat']=num(data.get('origin_lat'));upd['origin_lng']=num(data.get('origin_lng'));upd['origin_location_confirmed']=upd['origin_lat'] is not None and upd['origin_lng'] is not None;Supa.update('settings',t,{'id':'eq.1'},upd);audit(t,u,'update','settings',1,'Configurações alteradas',old,upd);return self.send_json({'ok':True})
            return self.send_json({'error':'Endpoint não encontrado'},404)
        except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError) as e:
            self._client_disconnected(e)
            return
        except SupaHTTPError as e:
            print(f'[API ERROR] {method} {path}: SupaHTTPError {e.status}: {e}')
            status=e.status if 400<=e.status<=599 else 502
            return self.send_json({'error':e.public_message},status)
        except RuntimeError as e:
            msg=str(e);print(f'[API ERROR] {method} {path}: {msg}');status=409 if 'duplicate key' in msg.lower() or 'violates unique' in msg.lower() or 'já existe' in msg.lower() else 400;return self.send_json({'error':msg},status)
        except Exception as e:
            print(f'[API ERROR] {method} {path}: {type(e).__name__}: {e}')
            return self.send_json({'error':str(e)},400)

    def static(self,path):
        if path=='/':path='/index.html'
        rel=Path(path.lstrip('/'))
        target=(STATIC_DIR/rel).resolve()
        try:target.relative_to(STATIC_DIR.resolve())
        except:return self.send_error(403)
        if not target.is_file():return self.send_error(404)
        stat=target.stat();cache_key=str(target)
        with _STATIC_ASSET_CACHE_LOCK:
            cached=_STATIC_ASSET_CACHE.get(cache_key)
            if cached and cached[0]==stat.st_mtime_ns and cached[1]==stat.st_size:
                data=cached[2]
            else:
                data=target.read_bytes()
                _STATIC_ASSET_CACHE[cache_key]=(stat.st_mtime_ns,stat.st_size,data)
        ctype=mimetypes.guess_type(str(target))[0] or 'application/octet-stream'
        etag=f'W/"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        if self.headers.get('If-None-Match')==etag:
            return self._send_payload(b'',ctype,status=304,cache_control='no-cache',extra_headers={'ETag':etag})
        versioned=bool((self.query().get('v') or [''])[0])
        if target.name in ('index.html','service-worker.js','sw.js'):
            cache_control='no-cache'
        elif versioned:
            cache_control='public, max-age=31536000, immutable'
        else:
            cache_control='public, max-age=3600'
        return self._send_payload(data,ctype,cache_control=cache_control,extra_headers={'ETag':etag})
    def log_message(self,fmt,*args): print(f'[{datetime.now().strftime("%H:%M:%S")}] {self.address_string()} - {fmt%args}')

class RotaHTTPServer(ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=True
    request_queue_size=64

def main():
    print('='*58)
    print(f'ROTA PROXIMA - BUILD {BUILD_ID}')
    if IS_RENDER:
        print(f'Rota Próxima + Supabase no Render: {os.environ.get("RENDER_EXTERNAL_URL","URL publica sera exibida pelo Render")}')
    else:
        print(f'Rota Próxima + Supabase em http://localhost:{PORT}')
    print(f'Escutando em: {HOST}:{PORT} (IPv4)')
    print('Banco remoto: Supabase Sao Paulo. routes.db nao e utilizado.')
    print('Supabase: sessao com refresh automatico, PEV via RPC e rotas atomicas.')
    print('='*58)
    RotaHTTPServer((HOST,PORT),AppHandler).serve_forever()

if __name__=='__main__':main()
