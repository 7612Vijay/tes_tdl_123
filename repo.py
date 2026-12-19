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

def parse_tally_amount(value):

    if value is None:
        return Decimal("0")

    value = str(value).strip()

    if not value:
        return Decimal("0")

    value = value.replace(",", "")
    value = value.replace("\u00a0", " ")
    value = value.replace("₹", "")
    value = value.replace("Rs.", "")
    value = value.replace("Rs", "")
    value = value.strip()

    # Remove Dr / Cr suffix
    if value.lower().endswith(("dr", "cr")):
        value = value[:-2].strip()

    # Parentheses indicate negative amount
    is_negative = value.startswith("(") and value.endswith(")")

    if is_negative:
        value = value[1:-1].strip()

    try:
        amount = Decimal(value)

        return -amount if is_negative else amount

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

        root = ET.fromstring(response.content)

    except requests.RequestException as exc:

        raise RuntimeError(
            f"Tally connection error: {str(exc)}"
        )

    except ET.ParseError as exc:

        raise RuntimeError(
            f"Invalid Tally XML response: {str(exc)}"
        )

    if root.findtext(".//HEADER/STATUS") == "0":
        raise RuntimeError("Tally XML request failed")

    return root


# ==================================================
# XML REQUEST BUILDER (COLLECTION)
# ==================================================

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
# EXTRACT RECORDS
# ==================================================

def extract_records(root, object_tag):

    records = []

    for obj in root.findall(f".//DATA//{object_tag}"):

        name = obj.attrib.get("NAME")

        if not name:
            name = obj.findtext("NAME")

        closing_balance = obj.findtext("CLOSINGBALANCE")

        if name:

            records.append({
                "name": name.strip(),
                "closing_balance": parse_tally_amount(closing_balance)
            })

    return records


def fetch_group_balances(tally_from, tally_to, collection_name):

    xml_request = build_collection_xml(
        collection_name=collection_name,
        object_type="Group",
        tally_from=tally_from,
        tally_to=tally_to,
        native_methods=["Name", "ClosingBalance"]
    )

    root = tally_request(xml_request)

    return {
        r["name"]: r["closing_balance"]
        for r in extract_records(root, "GROUP")
    }


# ==================================================
# 1. EBIT FETCHER (ONE DATE RANGE)
# ==================================================

def fetch_ebit_values(tally_from, tally_to):

    group_balances = fetch_group_balances(
        tally_from,
        tally_to,
        "EBITGroupCollection"
    )

    zero = Decimal("0")

    direct_incomes = group_balances.get("Direct Incomes", zero)
    indirect_incomes = group_balances.get("Indirect Incomes", zero)
    sales = group_balances.get("Sales Accounts", zero)
    direct_expenses = group_balances.get("Direct Expenses", zero)
    indirect_expenses = group_balances.get("Indirect Expenses", zero)
    purchase = group_balances.get("Purchase Accounts", zero)

    net_profit = abs(
        (direct_incomes + indirect_incomes + sales)
        - (direct_expenses + indirect_expenses + purchase)
    )

    # Interest ledgers under Indirect Expenses
    interest_xml = build_collection_xml(
        collection_name="EBITInterestLedgers",
        object_type="Ledger",
        tally_from=tally_from,
        tally_to=tally_to,
        native_methods=["Name", "Parent", "ClosingBalance"],
        extra_tags=(
            "                        <CHILDOF>Indirect Expenses</CHILDOF>\n"
            "                        <BELONGSTO>Yes</BELONGSTO>"
        )
    )

    interest_root = tally_request(interest_xml)

    interest_total = sum(
        (
            ledger["closing_balance"]
            for ledger in extract_records(interest_root, "LEDGER")
            if "interest" in ledger["name"].lower()
        ),
        zero
    )

    interest_value = abs(interest_total)
    ebit = net_profit + interest_value

    return {
        "Net Profit": float(net_profit),
        "Add: Interest": float(interest_value),
        "EBIT": float(ebit)
    }


# ==================================================
# 2. SELECTED BS FETCHER (ONE DATE RANGE)
# ==================================================

def fetch_bs_values(tally_from, tally_to):

    group_balances = fetch_group_balances(
        tally_from,
        tally_to,
        "GroupCollection"
    )

    zero = Decimal("0")

    return {
        "Bank Accounts": float(group_balances.get("Bank Accounts", zero)),
        "Cash-in-hand": float(group_balances.get("Cash-in-hand", zero)),
        "Sundry Creditors": float(group_balances.get("Sundry Creditors", zero))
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

    # ----------------------------------------------
    # NORMALIZE OPTIONAL FILE NAME
    # ----------------------------------------------

    file_name = file_name.strip() if file_name else None

    # ----------------------------------------------
    # CHECK TABLE BEFORE TALLY REQUEST
    # ----------------------------------------------

    if file_name:
        file_name = check_table_exists(file_name)

    # ----------------------------------------------
    # VALIDATE DATES
    # ----------------------------------------------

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

    # ----------------------------------------------
    # CREATE DATE RANGES
    # ----------------------------------------------

    if mode == "single":

        date_ranges = [(start, end)]

    else:

        date_ranges = []
        current = start

        while current <= end:
            date_ranges.append((current, current))
            current += timedelta(days=1)

    # ----------------------------------------------
    # EXECUTE TALLY REQUESTS
    # ----------------------------------------------

    all_rows = []

    for from_date, to_date in date_ranges:

        values = fetcher(
            from_date.strftime("%Y%m%d"),
            to_date.strftime("%Y%m%d")
        )

        row = {
            "From Date": from_date.strftime("%d-%b-%Y"),
            "To Date": to_date.strftime("%d-%b-%Y")
        }

        row.update(values)

        all_rows.append(row)

    # ----------------------------------------------
    # CREATE DATAFRAME
    # ----------------------------------------------

    expected_columns = ["From Date", "To Date"] + value_columns

    df = pd.DataFrame(
        all_rows,
        columns=expected_columns
    )

    # ----------------------------------------------
    # OPTIONAL DATABASE SAVE
    # ----------------------------------------------

    saved_to_database = False
    saved_table_name = None

    if file_name:

        save_dataframe_to_database(
            df=df,
            file_name=file_name
        )

        saved_to_database = True
        saved_table_name = file_name

    # ----------------------------------------------
    # RETURN JSON RESPONSE
    # ----------------------------------------------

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
    end_date="1-Mar-2026",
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
    end_date="1-Mar-2026",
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
            value_columns=["Bank Accounts", "Cash-in-hand", "Sundry Creditors"],

            file_name=file_name
        )

    except (ValueError, RuntimeError) as exc:

        return {
            "status": "error",
            "message": str(exc)
        }