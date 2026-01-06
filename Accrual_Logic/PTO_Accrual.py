# PTO_Accrual.py
# Run:
# py -3.13 -m streamlit run PTO_Accrual.py

import streamlit as st
import sqlite3
import threading
from datetime import date, datetime, timezone
import pandas as pd

# =============================
# CONFIG
# =============================

DB = "pto.db"

SICK_ANNUAL_HOURS = 40.0
VAC_ANNUAL_HOURS = 40.0

MONTHLY_SICK = (SICK_ANNUAL_HOURS / 12)
MONTHLY_VAC = (VAC_ANNUAL_HOURS / 12)

LOCK = threading.Lock()

# =============================
# DB
# =============================

@st.cache_resource
def get_db():
    db = sqlite3.connect(DB, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL;")
    db.execute("PRAGMA foreign_keys=ON;")
    db.execute("PRAGMA busy_timeout=8000;")
    return db

def now():
    return datetime.now(timezone.utc).isoformat()

def init_db():
    db = get_db()
    with LOCK:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS employees (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            hire_date TEXT NOT NULL,
            active INTEGER NOT NULL,
            created_ts TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS balances (
            emp_id TEXT PRIMARY KEY,
            sick_current REAL,
            sick_rollover REAL,
            vac_current REAL,
            vac_rollover REAL
        );

        CREATE TABLE IF NOT EXISTS transactions (
            ts TEXT,
            emp_id TEXT,
            action TEXT,
            bucket TEXT,
            field TEXT,
            hours REAL,
            note TEXT
        );

        CREATE TABLE IF NOT EXISTS system_state (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        """)
        db.commit()

# =============================
# HELPERS
# =============================

def get_state(k):
    r = get_db().execute("SELECT value FROM system_state WHERE key=?", (k,)).fetchone()
    return r["value"] if r else None

def set_state(k,v):
    get_db().execute("""
        INSERT INTO system_state VALUES (?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
    """,(k,v))

def employees(active_only=True):
    q = "SELECT id,name FROM employees"
    if active_only: q += " WHERE active=1"
    return {f"{r['name']} ({r['id']})": r["id"]
            for r in get_db().execute(q).fetchall()}

def balances(emp):
    r = get_db().execute("SELECT * FROM balances WHERE emp_id=?", (emp,)).fetchone()
    return dict(r)

# =============================
# CORE ACTIONS
# =============================

def add_employee(eid,name,hire):
    with LOCK:
        db=get_db()
        db.execute("INSERT INTO employees VALUES (?,?,?,?,?)",(eid,name,hire,1,now()))
        db.execute("INSERT INTO balances VALUES (?,?,?,?,?)",(eid,0,0,0,0))
        db.execute("INSERT INTO transactions VALUES (?,?,?,?,?,?,?)",(now(),eid,"STATUS","EMP",None,0,"Employee added"))
        db.commit()

def use(emp,field,hours,note):
    with LOCK:
        db=get_db()
        db.execute(f"UPDATE balances SET {field}={field}-? WHERE emp_id=?",(hours,emp))
        if balances(emp)[field] < 0:
            raise ValueError("Balance cannot go negative")
        db.execute("INSERT INTO transactions VALUES (?,?,?,?,?,?,?)",(now(),emp,"USE","PTO",field,-hours,note))
        db.commit()

def adjust(emp,field,delta,note):
    with LOCK:
        db=get_db()
        db.execute(f"UPDATE balances SET {field}={field}+? WHERE emp_id=?",(delta,emp))
        if balances(emp)[field] < 0:
            raise ValueError("Balance cannot go negative")
        db.execute("INSERT INTO transactions VALUES (?,?,?,?,?,?,?)",(now(),emp,"ADJUST","ADMIN",field,delta,note))
        db.commit()

def monthly(d):
    mk=f"{d.year}-{d.month:02d}"
    if get_state("last_month")==mk:
        raise ValueError("Monthly already run")

    with LOCK:
        db=get_db()
        for r in db.execute("SELECT id FROM employees WHERE active=1"):
            emp=r["id"]
            db.execute("UPDATE balances SET sick_current=sick_current+?, vac_current=vac_current+? WHERE emp_id=?",
                       (MONTHLY_SICK,MONTHLY_VAC,emp))
            db.execute("INSERT INTO transactions VALUES (?,?,?,?,?,?,?)",(now(),emp,"GRANT","SICK","sick_current",MONTHLY_SICK,mk))
            db.execute("INSERT INTO transactions VALUES (?,?,?,?,?,?,?)",(now(),emp,"GRANT","VAC","vac_current",MONTHLY_VAC,mk))
        set_state("last_month",mk)
        db.commit()

def rollover(year):
    with LOCK:
        db=get_db()
        for r in db.execute("SELECT * FROM balances"):
            if r["sick_current"]:
                db.execute("UPDATE balances SET sick_rollover=sick_rollover+?, sick_current=0 WHERE emp_id=?",(r["sick_current"],r["emp_id"]))
            if r["vac_current"]:
                db.execute("UPDATE balances SET vac_rollover=vac_rollover+?, vac_current=0 WHERE emp_id=?",(r["vac_current"],r["emp_id"]))
            db.execute("INSERT INTO transactions VALUES (?,?,?,?,?,?,?)",(now(),r["emp_id"],"ROLLOVER","YEAR",None,0,str(year)))
        set_state("last_roll",str(year))
        db.commit()

# =============================
# UI
# =============================

st.set_page_config("PTO System",layout="wide")
st.title("Firm PTO Management System")

init_db()
db=get_db()

t1,t2,t3,t4,t5=st.tabs(["Employees","Balances","Use / Adjust","Monthly / Rollover","Audit"])

# EMPLOYEES
with t1:
    st.subheader("Add Employee")
    with st.form("add"):
        eid=st.text_input("Employee ID")
        name=st.text_input("Name")
        d=st.date_input("Hire Date",date.today())
        if st.form_submit_button("Add"):
            try: add_employee(eid,name,str(d)); st.success("Added"); st.rerun()
            except Exception as e: st.error(str(e))

    rows = db.execute("SELECT * FROM employees").fetchall()
    st.dataframe(pd.DataFrame([dict(r) for r in rows]), use_container_width=True)

# BALANCES
with t2:
    rows = db.execute("""
    SELECT e.id, e.name, e.active, e.hire_date,
        b.sick_current, b.sick_rollover,
        b.vac_current, b.vac_rollover
    FROM employees e
    JOIN balances b ON e.id=b.emp_id
    ORDER BY e.name
    """).fetchall()

    data = []
    for r in rows:
        rec = dict(r)
        rec["sick_total"] = round(rec["sick_current"] + rec["sick_rollover"], 4)
        rec["vac_total"] = round(rec["vac_current"] + rec["vac_rollover"], 4)
        data.append(rec)

    st.dataframe(pd.DataFrame(data), use_container_width=True)

# USE / ADJUST
with t3:
    emps=employees()
    if emps:
        emp=emps[st.selectbox("Employee",emps)]
        field=st.selectbox("Bucket",["sick_current","sick_rollover","vac_current","vac_rollover"])
        hrs=st.number_input("Hours",0.0,1000.0,8.0,0.25)
        note=st.text_input("Note")
        if st.button("Use PTO"):
            try: use(emp,field,hrs,note); st.success("Recorded"); st.rerun()
            except Exception as e: st.error(str(e))

        st.divider()
        delta=st.number_input("Adjustment (+/-)",-1000.0,1000.0,0.0,0.25)
        note2=st.text_input("Admin note")
        if st.button("Apply Adjustment"):
            try: adjust(emp,field,delta,note2); st.success("Adjusted"); st.rerun()
            except Exception as e: st.error(str(e))

# MONTHLY
with t4:
    d=st.date_input("Grant month",date.today())
    if st.button("Run Monthly"):
        try: monthly(d); st.success("Granted"); st.rerun()
        except Exception as e: st.error(str(e))

    st.divider()
    y=st.number_input("Rollover year",2000,2100,date.today().year)
    if st.button("Run Year End"):
        rollover(y); st.success("Rolled over"); st.rerun()

# AUDIT
with t5:
    rows = db.execute("SELECT * FROM transactions ORDER BY ts DESC").fetchall()
    df = pd.DataFrame([dict(r) for r in rows])
    st.dataframe(df, use_container_width=True)
    st.download_button("Download CSV",df.to_csv(index=False),"pto_audit.csv","text/csv")
