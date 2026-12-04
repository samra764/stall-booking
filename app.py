"""
PROWESS Stall Booking App (Python / Streamlit)
Paste booking message -> preview + checks -> attach logo and receipt -> saved to Google Sheet and Drive.
"""
import io
import re
import threading
from datetime import datetime

import gspread
import streamlit as st
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload
from PIL import Image

HEAD = ['Booking ID', 'Submitted', 'Name', 'Brand Name', 'Brand Items', 'Booked For',
        'Booking Date', 'Contact', 'Stall Price', 'Discount %', 'Payable', 'Paid', 'Balance',
        'Payment Status', 'Logo', 'Receipt', 'Checks', 'Receipt Verified?']

LABELS = {
    'name': [r'vendor\s*name', r'owner\s*name', r'name'],
    'brand': [r'brand\s*name', r'business\s*name', r'shop\s*name', r'company\s*name', r'brand'],
    'items': [r'brand\s*items?', r'items?', r'products?'],
    'event': [r'booked\s*for', r'booking\s*for', r'event'],
    'paid': [r'paid\s*amount', r'amount\s*paid', r'paid'],
    'discount': [r'offered\s*discount\s*%?', r'discount\s*percent(?:age)?', r'discount\s*%?'],
    'date': [r'booking\s*date', r'date'],
    'contact': [r'(?:contact|phone|mobile|whatsapp)\s*(?:no\.?|number)?'],
}
LABEL_RE = re.compile(
    r'(?<![A-Za-z])(?:' + '|'.join(f'(?P<{k}>' + '|'.join(v) + ')' for k, v in LABELS.items()) + r')\s*[:=]\s*',
    re.I)
TITLES = {'name': 'Name', 'brand': 'Brand Name', 'items': 'Brand Items', 'event': 'Booked for',
          'paid': 'Paid Amount', 'discount': 'Offered Discount %', 'date': 'Booking date', 'contact': 'Contact'}

st.set_page_config(page_title="Stall Booking", page_icon=None, layout="centered")


# ---------------- connections ----------------
@st.cache_resource
def creds():
    g = st.secrets["google"]
    return Credentials(
        None, refresh_token=g["refresh_token"], token_uri="https://oauth2.googleapis.com/token",
        client_id=g["client_id"], client_secret=g["client_secret"],
        scopes=["https://www.googleapis.com/auth/spreadsheets",
                "https://www.googleapis.com/auth/drive"])


@st.cache_resource
def spreadsheet():
    return gspread.authorize(creds()).open_by_key(st.secrets["SHEET_ID"])


@st.cache_resource
def drive():
    return build("drive", "v3", credentials=creds(), cache_discovery=False)


@st.cache_resource
def save_lock():
    return threading.Lock()


# ---------------- parsing and checks ----------------
def norm(s):
    return re.sub(r'[^a-z]', '', str(s).lower())


def settings_rows():
    rows = spreadsheet().worksheet('Settings').get_all_values()[1:]
    return [r for r in rows if r and r[0].strip()]


def match_event(text, rows):
    """Match what was typed to an event name in the Settings tab (add a row there to add an event)."""
    t = norm(text)
    names = [r[0].strip() for r in rows]
    if len(t) < 3:
        return ''
    for n in names:
        if norm(n) == t or t in norm(n) or norm(n) in t:
            return n
    hits = [n for n in names if norm(n)[:3] == t[:3]]
    return hits[0] if len(hits) == 1 else ''


def parse_date(s):
    s = (s or "").strip()
    m = re.match(r'^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})$', s)
    try:
        if m:
            y = int(m.group(3))
            y = y + 2000 if y < 100 else y
            return datetime(y, int(m.group(2)), int(m.group(1))).date()
        m = re.match(r'^(\d{4})-(\d{1,2})-(\d{1,2})$', s)
        if m:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date()
        for fmt in ("%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y"):
            try:
                return datetime.strptime(s, fmt).date()
            except ValueError:
                pass
    except ValueError:
        return None
    return None


def num(s):
    s = re.sub(r'[^\d.]', '', str(s or ''))
    try:
        return float(s) if s else None
    except ValueError:
        return None


def analyse(text):
    clean = text.replace('*', '').replace('\uff1a', ':')
    found = list(LABEL_RE.finditer(clean))
    raw, dups = {}, []
    for i, m in enumerate(found):
        end = found[i + 1].start() if i + 1 < len(found) else len(clean)
        val = re.sub(r'\s+', ' ', clean[m.end():end]).strip(' ,;|')
        if m.lastgroup in raw:
            dups.append(m.lastgroup)
        else:
            raw[m.lastgroup] = val

    errors, warnings, f = [], [], {}
    for k in dict.fromkeys(dups):
        errors.append(f'{TITLES[k]} appears more than once')
    f['name'], f['brand'], f['items'] = (raw.get(k, '').strip() for k in ('name', 'brand', 'items'))
    for k, label in (('name', 'Name'), ('brand', 'Brand Name'), ('items', 'Brand Items')):
        if not f[k]:
            errors.append(f'{label} is missing')

    rows = settings_rows()
    f['event'] = match_event(raw.get('event', ''), rows)
    if not f['event']:
        errors.append('Booked for must be one of: ' + ', '.join(r[0].strip() for r in rows))

    f['paid'] = num(raw.get('paid'))
    if f['paid'] is None:
        errors.append('Paid Amount is missing or not a number')
    f['discount'] = num(raw.get('discount'))
    if f['discount'] is None:
        errors.append('Offered Discount % is missing or not a number (write 0 if none)')
    elif f['discount'] > 100:
        errors.append('Discount cannot be above 100%')

    f['date'] = parse_date(raw.get('date'))
    if not f['date']:
        errors.append('Booking date is missing or not a valid date (use 22/10/2026)')

    c = re.sub(r'[^\d+]', '', raw.get('contact', ''))
    c = re.sub(r'^\+92|^92', '0', c)
    f['contact'] = c
    if not re.match(r'^03\d{9}$', c):
        errors.append('Contact must be a Pakistani mobile number like 03001234567')

    # lookups
    ss = spreadsheet()
    row = next((r for r in rows if r[0].strip() == f['event']), [])
    f['price'] = num(row[1]) if len(row) > 1 else None
    total = num(row[2]) if len(row) > 2 else None
    ok_disc = f['discount'] is not None and f['discount'] <= 100
    f['payable'] = round(f['price'] * (1 - f['discount'] / 100)) if f['price'] is not None and ok_disc else None
    f['balance'] = f['payable'] - f['paid'] if f['payable'] is not None and f['paid'] is not None else None

    data = ss.worksheet('Bookings').get_all_values()[1:]
    same = [r for r in data if len(r) > 7 and r[5] == f['event']]
    prefix = norm(f['event'])[:3].upper() + '-'
    max_n = max([int(re.sub(r'\D', '', r[0]) or 0) for r in same] + [0])
    f['id'] = f"{prefix}{max_n + 1:03d}" if f['event'] else ''

    if f['event']:
        if any(r[7].lstrip("'") == c for r in same):
            warnings.append(f"This contact number already has a booking for {f['event']}")
        if f['brand'] and any(r[3].lower() == f['brand'].lower() for r in same):
            warnings.append(f"This brand already has a booking for {f['event']}")
        if total is not None and len(same) + 1 > total:
            warnings.append(f"Over stall capacity ({int(total)} stalls)")
        if f['price'] is None:
            warnings.append(f"Stall price for {f['event']} is not set in Settings")
        elif f['payable'] is not None and f['paid'] is not None and f['paid'] > f['payable']:
            warnings.append(f"Paid is more than payable (Rs {f['payable']:,})")
    return f, errors, warnings


# ---------------- saving ----------------
def shrink(upload):
    data = upload.getvalue()
    if upload.type and upload.type.startswith('image/'):
        img = Image.open(io.BytesIO(data)).convert('RGB')
        img.thumbnail((1600, 1600))
        buf = io.BytesIO()
        img.save(buf, 'JPEG', quality=82)
        return buf.getvalue(), 'image/jpeg', '.jpg'
    return data, upload.type or 'application/pdf', '.pdf'


def event_folder(event):
    d, root = drive(), st.secrets["FOLDER_ID"]
    q = (f"'{root}' in parents and name='{event}' and "
         "mimeType='application/vnd.google-apps.folder' and trashed=false")
    hit = d.files().list(q=q, fields="files(id)").execute().get('files', [])
    if hit:
        return hit[0]['id']
    meta = {'name': event, 'parents': [root], 'mimeType': 'application/vnd.google-apps.folder'}
    return d.files().create(body=meta, fields='id').execute()['id']


def upload(upload_file, name_base, folder_id):
    data, mime, ext = shrink(upload_file)
    media = MediaIoBaseUpload(io.BytesIO(data), mimetype=mime)
    res = drive().files().create(
        body={'name': name_base + ext, 'parents': [folder_id]},
        media_body=media, fields='webViewLink').execute()
    return res['webViewLink']


def save(text, logo, receipt):
    with save_lock():
        f, errors, warnings = analyse(text)  # re-check just before writing
        if errors:
            return None
        ws = spreadsheet().worksheet('Bookings')
        folder = event_folder(f['event'])
        base = f"{f['id']}_{re.sub(r'[^A-Za-z0-9]+', '-', f['brand'])}"
        logo_url = upload(logo, base + '_Logo', folder)
        receipt_url = upload(receipt, base + '_Receipt', folder)

        values = [f['id'], datetime.now().strftime('%Y-%m-%d %H:%M'), f['name'], f['brand'], f['items'],
                  f['event'], f['date'].isoformat(), "'" + f['contact'], '', f['discount'], '', f['paid'],
                  '', '', '', '', '; '.join(warnings), 'No']
        resp = ws.append_row(values, value_input_option='USER_ENTERED', table_range='A1')
        r = int(re.search(r'!A(\d+)', resp['updates']['updatedRange']).group(1))
        ws.batch_update([
            {'range': f'I{r}', 'values': [[f'=IFERROR(VLOOKUP(F{r},Settings!A:B,2,FALSE),"")']]},
            {'range': f'K{r}', 'values': [[f'=IF(I{r}="","",ROUND(I{r}*(1-J{r}/100),0))']]},
            {'range': f'M{r}', 'values': [[f'=IF(K{r}="","",K{r}-L{r})']]},
            {'range': f'N{r}', 'values': [[
                f'=IF(K{r}="","Set price",IF(L{r}>K{r},"Overpaid",IF(L{r}=K{r},"Paid in full",IF(L{r}=0,"Unpaid","Partial"))))']]},
            {'range': f'O{r}', 'values': [[f'=HYPERLINK("{logo_url}","View")']]},
            {'range': f'P{r}', 'values': [[f'=HYPERLINK("{receipt_url}","View")']]},
        ], value_input_option='USER_ENTERED')
        ws.format(f'G{r}', {'numberFormat': {'type': 'DATE', 'pattern': 'dd mmm yyyy'}})
        if warnings:
            ws.format(f'A{r}:R{r}', {'backgroundColor': {'red': 0.99, 'green': 0.89, 'blue': 0.89}})
        return f['id']


# ---------------- first-time setup ----------------
def first_time_setup():
    ss = spreadsheet()
    titles = [w.title for w in ss.worksheets()]
    for t in ('Bookings', 'Settings', 'Summary'):
        if t not in titles:
            ss.add_worksheet(t, rows=1000, cols=20)
    st_ws = ss.worksheet('Settings')
    st_ws.update('A1:C1', [['Event', 'Stall price (Rs)', 'Total stalls']])
    names = [r[0].strip() for r in settings_rows()]
    for name, total in (('Jacaranda', 70), ('AMBLEM', ''), ('December Dastan', '')):
        if name not in names:
            st_ws.append_row([name, '', total], value_input_option='USER_ENTERED')
    b = ss.worksheet('Bookings')
    b.update('A1:R1', [HEAD])
    b.freeze(rows=1)
    b.format('A1:R1', {'textFormat': {'bold': True}, 'backgroundColor': {'red': .85, 'green': .82, 'blue': .92}})
    ss.batch_update({'requests': [{'setDataValidation': {
        'range': {'sheetId': b.id, 'startRowIndex': 1, 'endRowIndex': 1000, 'startColumnIndex': 17, 'endColumnIndex': 18},
        'rule': {'condition': {'type': 'ONE_OF_LIST', 'values': [{'userEnteredValue': 'No'}, {'userEnteredValue': 'Yes'}]},
                 'showCustomUi': True}}}]})
    s = ss.worksheet('Summary')
    s.update('A1:G1', [['Event', 'Stalls booked', 'Total stalls', 'Remaining', 'Payable (Rs)',
                        'Collected (Rs)', 'Outstanding (Rs)']])
    for r in range(2, len(settings_rows()) + 2):
        s.update(f'A{r}:G{r}', [[f'=Settings!A{r}', f'=COUNTIF(Bookings!F:F,A{r})', f'=Settings!C{r}',
                                 f'=IF(C{r}="","",C{r}-B{r})', f'=SUMIF(Bookings!F:F,A{r},Bookings!K:K)',
                                 f'=SUMIF(Bookings!F:F,A{r},Bookings!L:L)', f'=E{r}-F{r}']],
                 value_input_option='USER_ENTERED')


# ---------------- page ----------------
st.title("PROWESS stall booking")

if st.secrets.get("APP_PASSWORD"):
    if st.text_input("Password", type="password") != st.secrets["APP_PASSWORD"]:
        st.stop()

with st.expander("First-time setup"):
    st.caption("Creates or refreshes the Bookings, Settings and Summary tabs. Safe to run again: it keeps your prices.")
    if st.button("Create sheet tabs"):
        first_time_setup()
        st.success("Done. Now enter the stall prices in the Settings tab.")

if 'done' in st.session_state:
    st.success(f"Saved as {st.session_state.pop('done')}")

n = st.session_state.setdefault("n", 0)
st.caption("The details can be in any order. Each one needs its label, like Name: or Contact:")
text = st.text_area("Booking details", key=f"raw{n}", height=220,
                    placeholder="Name:\nBrand Name:\nBrand Items:\nBooked for: Jacranda / AMBLEM / December Dastan\n"
                                "Paid Amount:\nOffered Discount %:\nBooking date:\nContact:")

if text.strip():
    f, errors, warnings = analyse(text)
    for e in errors:
        st.error(e)
    if not errors:
        for w in warnings:
            st.warning(w)
        rs = lambda n: '-' if n is None else f"Rs {n:,.0f}"
        st.table({
            'Booking ID': f['id'], 'Name': f['name'], 'Brand': f['brand'], 'Items': f['items'],
            'Booked for': f['event'], 'Booking date': f['date'].strftime('%d %b %Y'), 'Contact': f['contact'],
            'Stall price': rs(f['price']), 'Discount': f"{f['discount']:g}%", 'Payable': rs(f['payable']),
            'Paid': rs(f['paid']), 'Balance': rs(f['balance']),
        }.items())
        logo = st.file_uploader("Brand logo", type=['png', 'jpg', 'jpeg', 'webp'], key=f"logo{n}")
        receipt = st.file_uploader("Payment receipt", type=['png', 'jpg', 'jpeg', 'pdf'], key=f"rec{n}")
        force = st.checkbox("Save anyway, with the flags above") if warnings else True
        if st.button("Save booking", type="primary"):
            if not logo or not receipt:
                st.error("Attach both the logo and the payment receipt")
            elif not force:
                st.error("Tick 'Save anyway' to save with the flags")
            else:
                with st.spinner("Saving..."):
                    bid = save(text, logo, receipt)
                if bid:
                    st.session_state['done'] = bid
                    st.session_state['n'] = n + 1
                    st.rerun()
