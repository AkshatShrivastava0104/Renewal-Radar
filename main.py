import streamlit as st
import sqlite3
import fitz  # PyMuPDF
from datetime import datetime, timedelta
from pydantic import BaseModel, Field
from google import genai
from google.genai import types

# --- 1. DATABASE SETUP (SQLite) ---
conn = sqlite3.connect("contracts.db", check_same_thread=False)
c = conn.cursor()

c.execute('''CREATE TABLE IF NOT EXISTS contracts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier_name TEXT,
    renewal_date TEXT,
    notice_period_days INTEGER,
    auto_renew BOOLEAN,
    amount REAL,
    deadline_date TEXT,
    draft_email TEXT,
    status TEXT
)''')

c.execute('''CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT,
    action_taken TEXT,
    actor TEXT,
    contract_id INTEGER
)''')
conn.commit()

def log_action(contract_id: int, action: str, actor: str):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c.execute("INSERT INTO audit_logs (timestamp, action_taken, actor, contract_id) VALUES (?, ?, ?, ?)",
              (ts, action, actor, contract_id))
    conn.commit()

# --- 2. STRUCTURED EXTRACTION SCHEMA ---
class ContractData(BaseModel):
    supplier_name: str = Field(description="Vendor or supplier company name")
    renewal_date: str = Field(description="Renewal date in YYYY-MM-DD format")
    notice_period_days: int = Field(description="Cancellation notice period in days")
    auto_renew: bool = Field(description="True if contract auto-renews, else False")
    amount: float = Field(description="Total contract renewal value in USD")

# --- 3. AI EXTRACTION & EMAIL GENERATION ---
client = genai.Client() # Set GEMINI_API_KEY in environment

def extract_from_pdf(pdf_bytes) -> ContractData:
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    text = "\n".join([page.get_text() for page in doc])

    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=f"Extract contract details from this text:\n\n{text}",
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=ContractData,
            temperature=0.1,
        ),
    )
    return ContractData.model_validate_json(response.text)

def generate_draft_email(data: ContractData, deadline_str: str) -> str:
    prompt = f"""
    Write a concise, professional email to {data.supplier_name} regarding contract renewal.
    Details: Renewal Date: {data.renewal_date}, Amount: ${data.amount}, Auto-renew: {data.auto_renew}.
    Notice deadline is {deadline_str}. Ask to confirm terms or initiate cancellation review before the deadline.
    """
    res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
    return res.text

# --- 4. STREAMLIT UI ---
st.set_page_config(page_title="Contract AI Pipeline", layout="wide")
st.title("📄 Autonomous Contract Renewal Pipeline")

# Sidebar: Threshold Control
st.sidebar.header("⚙️ Autonomy Guardrails")
threshold = st.sidebar.slider("Auto-Approval Threshold ($ USD)", min_value=500, max_value=50000, value=5000, step=500)

# Step A: Upload & Process PDF
uploaded_file = st.file_uploader("Upload Contract PDF", type=["pdf"])
if uploaded_file and st.button("Run Extraction Pipeline"):
    with st.spinner("Extracting data & checking deadlines..."):
        extracted = extract_from_pdf(uploaded_file.read())

        # Alert & Action Logic: Deadline = Renewal Date - Notice Period
        ren_date = datetime.strptime(extracted.renewal_date, "%Y-%m-%d")
        deadline_date = ren_date - timedelta(days=extracted.notice_period_days)
        deadline_str = deadline_date.strftime("%Y-%m-%d")
        days_left = (deadline_date - datetime.now()).days

        # Generate Draft Email
        draft = generate_draft_email(extracted, deadline_str)

        # Autonomy Rule Check
        if extracted.amount < threshold:
            status = "Auto-Drafted / Ready to Send"
        else:
            status = "Pending Manager Approval"

        # Save Contract
        c.execute('''INSERT INTO contracts 
            (supplier_name, renewal_date, notice_period_days, auto_renew, amount, deadline_date, draft_email, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
            (extracted.supplier_name, extracted.renewal_date, extracted.notice_period_days,
             extracted.auto_renew, extracted.amount, deadline_str, draft, status))
        contract_id = c.lastrowid
        conn.commit()

        # Audit Logs
        log_action(contract_id, f"Extracted PDF (${extracted.amount}, Deadline: {deadline_str})", "AI")
        log_action(contract_id, f"Status set to '{status}' (Threshold: ${threshold})", "AI")
        st.success(f"Processed {extracted.supplier_name}! ({days_left} days left until notice deadline)")

# Step B: Dashboard & Approval Queue
st.divider()
st.subheader("📊 Contracts & Approval Queue")

rows = c.execute("SELECT * FROM contracts ORDER BY id DESC").fetchall()
for row in rows:
    cid, supplier, r_date, notice, auto_ren, amt, d_date, email_txt, status = row
    with st.expander(f"#{cid} | {supplier} — ${amt:,.2f} | Status: {status}", expanded=True):
        col1, col2 = st.columns([1, 2])
        with col1:
            st.write(f"**Renewal Date:** {r_date}")
            st.write(f"**Notice Period:** {notice} days")
            st.write(f"**Action Deadline:** `{d_date}`")
            st.write(f"**Auto-Renew:** {'Yes' if auto_ren else 'No'}")

            # Manager Approval Button
            if status == "Pending Manager Approval":
                if st.button("✅ Approve & Mark Ready", key=f"app_{cid}"):
                    c.execute("UPDATE contracts SET status = 'Approved / Ready to Send' WHERE id = ?", (cid,))
                    conn.commit()
                    log_action(cid, "Manager approved high-value contract action", "Manager")
                    st.rerun()

        with col2:
            st.text_area("Drafted Email", email_txt, height=140, key=f"mail_{cid}")

        # Step C: Audit Log Timeline
        st.markdown("**🕒 Audit Trail**")
        logs = c.execute("SELECT timestamp, actor, action_taken FROM audit_logs WHERE contract_id = ? ORDER BY id ASC", (cid,)).fetchall()
        for ts, actor, act in logs:
            badge = "🤖" if actor == "AI" else "👤"
            st.caption(f"`{ts}` | {badge} **{actor}**: {act}")
