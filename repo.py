import os
import re
from dotenv import load_dotenv
import requests
import pandas as pd
import xml.etree.ElementTree as ET

from requests.auth import HTTPBasicAuth
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta

from sqlalchemy import create_engine, inspect


load_dotenv()


# ==================================================
# DATABASE CONNECTION
# ==================================================

DATABASE_URL = (
    f"postgresql://{os.getenv('DB_USER')}:"
    f"{os.getenv('DB_PASSWORD')}@"
    f"{os.getenv('DB_HOST')}:"
    f"{os.getenv('DB_PORT')}/"
    f"{os.getenv('DB_NAME')}"
)

engine = create_engine(DATABASE_URL)


# ==================================================
# TALLY CONNECTION
# ==================================================

TALLY_URL = os.getenv("TALLY_URL")
username = os.getenv("TALLY_USERNAME")
password = os.getenv("TALLY_PASSWORD")

# Optional: exact company name if more than one company is open
COMPANY_NAME = os.getenv("TALLY_COMPANY", "")


# ==================================================
# DATABASE TABLE HELPERS
# ==================================================

def check_table_exists(file_name: str):
    """
    Validate the requested table name and check
    whether the table already exists.
    """

    file_name = file_name.strip()

    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", file_name):
        raise ValueError(
            "Invalid filename. Use letters, numbers and underscores. "
            "The name must start with a letter or underscore."
        )

    inspector = inspect(engine)

    if inspector.has_table(file_name):
        raise FileExistsError(
            f"Table '{file_name}' already exists in the database."
        )

    return file_name


def save_dataframe_to_database(df: pd.DataFrame, file_name: str):
    """
    Save DataFrame into PostgreSQL.
    Existing tables are never replaced.
    """

    df.to_sql(
        name=file_name,
        con=engine,
        if_exists="fail",
        index=False
    )

    return {
        "saved_to_database": True,
        "table_name": file_name
    }


# ==================================================
# DATE HELPER
# ==================================================

def parse_date(value):

    for fmt in ("%d-%b-%Y", "%Y-%m-%d"):

        try:
            return datetime.strptime(value, fmt).date()

        except ValueError:
            continue

    raise ValueError(
        f"Invalid date: {value}. Use DD-MMM-YYYY or YYYY-MM-DD"
    )


# ==================================================
# SAFE TALLY AMOUNT PARSER
# ==================================================

def parse_tally_amount(value, dr_is_negative=True):

    if value is None:
        return Decimal("0")

    value = str(value).strip().replace("\u00a0", " ")

    if not value:
        return Decimal("0")

    for token in (",", "₹", "Rs.", "Rs"):
        value = value.replace(token, "")

    value = value.strip()

    lower_val = value.lower()
    is_dr = lower_val.endswith("dr")
    is_cr = lower_val.endswith("cr")

    if is_dr or is_cr:
        value = value[:-2].strip()

    is_negative = value.startswith("(") and value.endswith(")")

    if is_negative:
        value = value[1:-1].strip()

    try:
        amount = Decimal(value)

        if is_negative:
            amount = -amount
        elif is_dr and dr_is_negative:
            amount = -abs(amount)
        elif is_cr and dr_is_negative:
            amount = abs(amount)

        return amount

    except InvalidOperation:
        return Decimal("0")


# ==================================================
# TALLY REQUEST
# ==================================================

def tally_request(xml_request):

    try:

        response = requests.post(
            TALLY_URL,
            data=xml_request.encode("utf-8"),
            headers={
                "Content-Type": "text/xml; charset=utf-8"
            },
            auth=HTTPBasicAuth(username, password),
            timeout=60
        )

        response.raise_for_status()

        raw = response.content.decode("utf-8", errors="replace")

        # Remove control characters that XML does not allow
        raw = re.sub(r"&#([0-8]|1[124-9]|2\d|3[01]);", "", raw)
        raw = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", raw)

        root = ET.fromstring(raw)

    except requests.RequestException as exc:

        raise RuntimeError(
            f"Tally connection error: {str(exc)}"
        )

    except ET.ParseError as exc:

        raise RuntimeError(
            f"Invalid Tally XML response: {str(exc)}"
        )

    status = root.findtext(".//HEADER/STATUS")
    line_error = root.findtext(".//LINEERROR")

    if status == "0" or line_error:
        raise RuntimeError(
            f"Tally XML request failed: {line_error or 'STATUS 0'}"
        )

    return root


# ==================================================
# XML REQUEST BUILDER (COLLECTION)
# ==================================================

def company_tag():

    if COMPANY_NAME:
        return f"<SVCURRENTCOMPANY>{COMPANY_NAME}</SVCURRENTCOMPANY>"

    return ""


def build_collection_xml(
    collection_name,
    object_type,
    tally_from,
    tally_to,
    native_methods,
    extra_tags=""
):

    methods = "\n".join(
        f"                        <NATIVEMETHOD>{m}</NATIVEMETHOD>"
        for m in native_methods
    )

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<ENVELOPE>
    <HEADER>
        <VERSION>1</VERSION>
        <TALLYREQUEST>EXPORT</TALLYREQUEST>
        <TYPE>COLLECTION</TYPE>
        <ID>{collection_name}</ID>
    </HEADER>
    <BODY>
        <DESC>
            <STATICVARIABLES>
                <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
                {company_tag()}
                <SVFROMDATE TYPE="Date">{tally_from}</SVFROMDATE>
                <SVTODATE TYPE="Date">{tally_to}</SVTODATE>
            </STATICVARIABLES>
            <TDL>
                <TDLMESSAGE>
                    <COLLECTION NAME="{collection_name}"
                                ISINITIALIZE="Yes">
                        <TYPE>{object_type}</TYPE>
{extra_tags}
{methods}
                    </COLLECTION>
                </TDLMESSAGE>
            </TDL>
        </DESC>
    </BODY>
</ENVELOPE>"""


# ==================================================
# 1. EBIT FETCHER (ONE DATE RANGE)
# ==================================================

def build_pnl_xml(tally_from, tally_to):

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<ENVELOPE>
    <HEADER>
        <TALLYREQUEST>Export Data</TALLYREQUEST>
    </HEADER>
    <BODY>
        <EXPORTDATA>
            <REQUESTDESC>
                <REPORTNAME>Profit and Loss</REPORTNAME>
                <STATICVARIABLES>
                    <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
                    {company_tag()}
                    <SVFROMDATE>{tally_from}</SVFROMDATE>
                    <SVTODATE>{tally_to}</SVTODATE>
                    <EXPLODEFLAG>No</EXPLODEFLAG>
                </STATICVARIABLES>
            </REQUESTDESC>
        </EXPORTDATA>
    </BODY>
</ENVELOPE>"""


def extract_net_profit_from_pnl(pnl_root):
    """
    Read <DSPACCNAME> / <PLAMT> pairs from Tally's Profit & Loss XML.
    Uses the explicit Nett Profit / Nett Loss row when present,
    otherwise sums all top-level rows (BSMAINAMT).
    Credits are positive, debits are negative.
    """

    envelope = pnl_root if pnl_root.tag == "ENVELOPE" else pnl_root.find(".//ENVELOPE")

    if envelope is None:
        envelope = pnl_root

    pnl_rows = []
    current_label = None

    for elem in list(envelope):

        if elem.tag == "DSPACCNAME":

            disp = elem.findtext("DSPDISPNAME")
            current_label = disp.strip() if disp else ""

        elif elem.tag == "PLAMT" and current_label is not None:

            pnl_rows.append({
                "label": current_label,
                "main_amt": parse_tally_amount(elem.findtext("BSMAINAMT")),
                "sub_amt": parse_tally_amount(elem.findtext("PLSUBAMT")),
            })

            current_label = None

    if not pnl_rows:
        raise RuntimeError(
            "No <DSPACCNAME>/<PLAMT> rows found in Tally P&L XML."
        )

    for row in pnl_rows:

        label = row["label"].lower()

        if label in ("nett profit", "net profit", "nett loss", "net loss"):

            amt = (
                row["main_amt"]
                if row["main_amt"] != Decimal("0")
                else row["sub_amt"]
            )

            return (-abs(amt) if "loss" in label else abs(amt)), pnl_rows

    net_profit = sum((r["main_amt"] for r in pnl_rows), Decimal("0"))

    return net_profit, pnl_rows


def extract_interest_ledgers(root):

    records = []

    for obj in root.findall(".//DATA//LEDGER"):

        name = obj.attrib.get("NAME") or obj.findtext("NAME")

        if not name:
            continue

        nett_val = obj.findtext("NETT")
        closing_val = obj.findtext("CLOSINGBALANCE")

        raw_val = nett_val if (nett_val and nett_val.strip()) else closing_val

        records.append({
            "name": name.strip(),
            "period_amount": parse_tally_amount(raw_val)
        })

    return records


def fetch_ebit_values(from_date, to_date):

    tally_from = from_date.strftime("%d-%b-%Y")
    tally_to = to_date.strftime("%d-%b-%Y")

    # Net profit straight from Tally's own Profit & Loss report
    pnl_root = tally_request(build_pnl_xml(tally_from, tally_to))

    net_profit, _ = extract_net_profit_from_pnl(pnl_root)

    # Interest ledgers under Indirect Expenses
    interest_xml = build_collection_xml(
        collection_name="EBITInterestLedgers",
        object_type="Ledger",
        tally_from=tally_from,
        tally_to=tally_to,
        native_methods=["Name", "Parent", "Nett", "ClosingBalance"],
        extra_tags=(
            "                        <CHILDOF>Indirect Expenses</CHILDOF>\n"
            "                        <BELONGSTO>Yes</BELONGSTO>"
        )
    )

    interest_root = tally_request(interest_xml)

    interest_signed = sum(
        (
            ledger["period_amount"]
            for ledger in extract_interest_ledgers(interest_root)
            if "interest" in ledger["name"].lower()
        ),
        Decimal("0")
    )

    # Interest is a debit (negative), so flip the sign to add it back
    interest_value = -interest_signed

    ebit = net_profit + interest_value

    return {
        "Net Profit": float(net_profit),
        "Add: Interest": float(interest_value),
        "EBIT": float(ebit)
    }


# ==================================================
# 2. SELECTED BS FETCHER (ONE DATE RANGE)
# ==================================================

def fetch_bs_values(from_date, to_date):

    tally_from = from_date.strftime("%Y%m%d")
    tally_to = to_date.strftime("%Y%m%d")

    xml_request = build_collection_xml(
        collection_name="GroupCollection",
        object_type="Group",
        tally_from=tally_from,
        tally_to=tally_to,
        native_methods=["Name", "ClosingBalance"]
    )

    root = tally_request(xml_request)

    balances = {}

    for group in root.findall(".//DATA//GROUP"):

        name = group.attrib.get("NAME") or group.findtext("NAME")

        if name:
            balances[name.strip()] = parse_tally_amount(
                group.findtext("CLOSINGBALANCE")
            )

    zero = Decimal("0")

    bank = balances.get("Bank Accounts", zero)
    cash = balances.get("Cash-in-hand", zero)
    creditors = balances.get("Sundry Creditors", zero)

    # Cash + Bank as positive amounts, then subtract from Sundry Creditors
    total = creditors - (abs(bank) + abs(cash))

    return {
        "Bank Accounts": float(bank),
        "Cash-in-hand": float(cash),
        "Sundry Creditors": float(creditors),
        "Total": float(total)
    }


# ==================================================
# COMMON REPORT EXECUTION ENGINE
# ==================================================

def execute_report(
    start_date,
    end_date,
    mode,
    report_id,
    fetcher,
    value_columns,
    file_name=None
):

    file_name = file_name.strip() if file_name else None

    # Check table before any Tally request
    if file_name:
        file_name = check_table_exists(file_name)

    # Validate dates
    start = parse_date(start_date)
    end = parse_date(end_date)

    if start > end:
        raise ValueError(
            "Start date cannot be greater than end date"
        )

    if mode not in ("single", "loop"):
        raise ValueError(
            "Mode must be single or loop"
        )

    # Create date ranges
    if mode == "single":

        date_ranges = [(start, end)]

    else:

        date_ranges = []
        current = start

        while current <= end:
            date_ranges.append((current, current))
            current += timedelta(days=1)

    # Execute Tally requests (fetchers receive date objects)
    all_rows = []

    for from_date, to_date in date_ranges:

        values = fetcher(from_date, to_date)

        row = {
            "From Date": from_date.strftime("%d-%b-%Y"),
            "To Date": to_date.strftime("%d-%b-%Y")
        }

        row.update(values)

        all_rows.append(row)

    # Create DataFrame
    df = pd.DataFrame(
        all_rows,
        columns=["From Date", "To Date"] + value_columns
    )

    # Optional database save
    saved_to_database = False
    saved_table_name = None

    if file_name:

        save_dataframe_to_database(
            df=df,
            file_name=file_name
        )

        saved_to_database = True
        saved_table_name = file_name

    return {
        "status": "success",
        "report": report_id,
        "mode": mode,

        "start_date": start.strftime("%d-%b-%Y"),
        "end_date": end.strftime("%d-%b-%Y"),

        "total_requests": len(date_ranges),
        "total_source_records": len(all_rows) * len(value_columns),
        "total_records": len(df),

        "saved_to_database": saved_to_database,
        "table_name": saved_table_name,

        "columns": list(df.columns),

        "data": df.astype(object).where(
            pd.notna(df), None
        ).to_dict(orient="records")
    }


# ==================================================
# 1. EBIT INTEREST REPORT
# ==================================================

def get_ebit_interest_report(
    start_date="1-Apr-2025",
    end_date="31-Mar-2026",
    mode="single",
    file_name=None
):

    try:

        return execute_report(
            start_date=start_date,
            end_date=end_date,
            mode=mode,

            report_id="EBITInterestReport",
            fetcher=fetch_ebit_values,
            value_columns=["Net Profit", "Add: Interest", "EBIT"],

            file_name=file_name
        )

    except (ValueError, RuntimeError) as exc:

        return {
            "status": "error",
            "message": str(exc)
        }


# ==================================================
# 2. SELECTED BS BALANCES
# ==================================================

def get_selected_bs_balances(
    start_date="1-Apr-2025",
    end_date="31-Mar-2026",
    mode="single",
    file_name=None
):

    try:

        return execute_report(
            start_date=start_date,
            end_date=end_date,
            mode=mode,

            report_id="BSSelectedGroupsReport",
            fetcher=fetch_bs_values,
            value_columns=["Bank Accounts", "Cash-in-hand", "Sundry Creditors","Total"],

            file_name=file_name
        )

    except (ValueError, RuntimeError) as exc:

        return {
            "status": "error",
            "message": str(exc)
        }



    # Paste this at the END of repo.py

# ==================================================
# 3. DPO FETCHER (ONE DATE RANGE)
# ==================================================

def fetch_group_ledgers(group_name, tally_from, tally_to):

    xml_request = build_collection_xml(
        collection_name="DPOLedgers",
        object_type="Ledger",
        tally_from=tally_from,
        tally_to=tally_to,
        native_methods=["Name", "OpeningBalance", "ClosingBalance"],
        extra_tags=(
            f"                        <CHILDOF>{group_name}</CHILDOF>\n"
            "                        <BELONGSTO>Yes</BELONGSTO>"
        )
    )

    root = tally_request(xml_request)

    # Credit is positive, debit is negative
    return [
        {
            "opening": parse_tally_amount(ledger.findtext("OPENINGBALANCE")),
            "closing": parse_tally_amount(ledger.findtext("CLOSINGBALANCE"))
        }
        for ledger in root.findall(".//DATA//LEDGER")
    ]


def fetch_purchase_total(tally_from, tally_to):

    xml_request = build_collection_xml(
        collection_name="DPOPurchases",
        object_type="Voucher",
        tally_from=tally_from,
        tally_to=tally_to,
        native_methods=["Date", "VoucherTypeName", "Amount"],
        extra_tags="                        <FILTER>DPOType, DPORange, DPOValid</FILTER>"
    )

    formulae = """
                    <SYSTEM TYPE="Formulae" NAME="DPOType">$$IsPurchase:$VoucherTypeName</SYSTEM>
                    <SYSTEM TYPE="Formulae" NAME="DPORange">$Date &gt;= ##SVFromDate AND $Date &lt;= ##SVToDate</SYSTEM>
                    <SYSTEM TYPE="Formulae" NAME="DPOValid">NOT $IsCancelled AND NOT $IsOptional</SYSTEM>"""

    xml_request = xml_request.replace("</COLLECTION>", "</COLLECTION>" + formulae)

    root = tally_request(xml_request)

    return sum(
        (
            abs(parse_tally_amount(voucher.findtext("AMOUNT")))
            for voucher in root.findall(".//DATA//VOUCHER")
        ),
        Decimal("0")
    )


def fetch_dpo_values(from_date, to_date):

    tally_from = from_date.strftime("%Y%m%d")
    tally_to = to_date.strftime("%Y%m%d")

    days = (to_date - from_date).days + 1
    zero = Decimal("0")

    creditors = fetch_group_ledgers("Sundry Creditors", tally_from, tally_to)
    indirect = fetch_group_ledgers("Indirect Expenses", tally_from, tally_to)

    payables = sum((abs(r["closing"]) for r in creditors), zero)
    purchases = fetch_purchase_total(tally_from, tally_to)

    # Expenses are debits (negative), so opening - closing is positive
    expenses = sum((r["opening"] - r["closing"] for r in indirect), zero)

    denominator = purchases + expenses

    dpo = (
        round(float(payables / denominator * days), 2)
        if denominator > 0 else None
    )

    return {
        "Days": days,
        "Closing Payables": float(payables),
        "Purchases": float(purchases),
        "Indirect Expenses": float(expenses),
        "DPO": dpo
    }


# ==================================================
# 3. DPO REPORT
# ==================================================

def get_dpo_report(
    start_date="1-Apr-2025",
    end_date="31-Mar-2026",
    mode="single",
    file_name=None
):

    try:

        return execute_report(
            start_date=start_date,
            end_date=end_date,
            mode=mode,

            report_id="DPOReport",
            fetcher=fetch_dpo_values,
            value_columns=["Days", "Closing Payables", "Purchases", "Indirect Expenses", "DPO"],

            file_name=file_name
        )

    except (ValueError, RuntimeError) as exc:

        return {
            "status": "error",
            "message": str(exc)
        }