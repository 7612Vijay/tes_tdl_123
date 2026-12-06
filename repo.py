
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
# COMMON XML HELPERS
# ==================================================

def local_tag(element):
    return element.tag.rsplit("}", 1)[-1].upper()


def get_text(element, tag):
    for child in element.iter():
        if local_tag(child) == tag.upper():
            return "".join(child.itertext()).strip()

    return ""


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
# DECIMAL HELPER
# ==================================================

def to_decimal(value):

    if not value:
        return None

    match = re.search(
        r"[-+]?\d[\d,]*(?:\.\d+)?",
        value.replace("\u00a0", " ")
    )

    if not match:
        return None

    try:
        return Decimal(match.group(0).replace(",", ""))

    except InvalidOperation:
        return None


# ==================================================
# DR / CR HELPER
# ==================================================

def parse_dr_cr_amount(value):

    if not value:
        return None, ""

    cleaned = value.replace("\u00a0", " ").strip()

    dr_cr = ""

    if cleaned.endswith(("Dr", "Cr")):
        dr_cr = cleaned[-2:]

    amount = to_decimal(cleaned)

    return amount, dr_cr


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

        return ET.fromstring(response.content)

    except requests.RequestException as exc:

        raise RuntimeError(
            f"Tally connection error: {str(exc)}"
        )

    except ET.ParseError as exc:

        raise RuntimeError(
            f"Invalid Tally XML response: {str(exc)}"
        )


# ==================================================
# COMMON REPORT EXECUTION ENGINE
# ==================================================

def execute_report(
    start_date,
    end_date,
    mode,
    report_id,
    row_tag,
    value_tag,
    report_type,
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

    # ==================================================
    # CREATE DATE RANGES
    # ==================================================

    if mode == "single":

        date_ranges = [(start, end)]

    else:

        date_ranges = []

        current = start

        while current <= end:

            date_ranges.append(
                (current, current)
            )

            current += timedelta(days=1)

    all_rows = []

    # ==================================================
    # EXECUTE TALLY REQUESTS
    # ==================================================

    for from_date, to_date in date_ranges:

        tally_from = from_date.strftime("%d-%b-%Y")
        tally_to = to_date.strftime("%d-%b-%Y")

        xml_request = f"""<?xml version="1.0" encoding="UTF-8"?>
<ENVELOPE>
    <HEADER>
        <VERSION>1</VERSION>
        <TALLYREQUEST>Export</TALLYREQUEST>
        <TYPE>Data</TYPE>
        <ID>{report_id}</ID>
    </HEADER>
    <BODY>
        <DESC>
            <STATICVARIABLES>
                <SVFROMDATE TYPE="Date">{tally_from}</SVFROMDATE>
                <SVTODATE TYPE="Date">{tally_to}</SVTODATE>
                <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
            </STATICVARIABLES>
        </DESC>
    </BODY>
</ENVELOPE>"""

        root = tally_request(xml_request)

        # ------------------------------------------
        # EXTRACT REPORT ROWS
        # ------------------------------------------

        for element in root.iter():

            if local_tag(element) not in {
                row_tag,
                "TOTALROW"
            }:
                continue

            particulars = get_text(
                element,
                "PARTICULARS"
            )

            raw_value = get_text(
                element,
                value_tag
            )

            if (
                not particulars
                or particulars.casefold() == "particulars"
            ):
                continue

            row = {
                "From Date": tally_from,
                "To Date": tally_to,
                "Particulars": particulars
            }

            # --------------------------------------
            # EBIT REPORT
            # --------------------------------------

            if report_type == "ebit":

                amount = to_decimal(raw_value)

                row.update({
                    "Raw Amount": raw_value,
                    "Amount": (
                        float(amount)
                        if amount is not None
                        else None
                    )
                })

            # --------------------------------------
            # SELECTED BS REPORT
            # --------------------------------------

            elif report_type == "bs":

                amount, dr_cr = parse_dr_cr_amount(
                    raw_value
                )

                row.update({
                    "Raw Closing Balance": raw_value,
                    "Amount": (
                        float(amount)
                        if amount is not None
                        else None
                    ),
                    "Dr/Cr": dr_cr
                })

            all_rows.append(row)

    # ==================================================
    # CREATE DATAFRAME
    # ==================================================

    source_df = pd.DataFrame(all_rows)

    # ----------------------------------------------
    # SELECTED BS COLUMN NAMES
    # ----------------------------------------------

    if report_type == "bs":

        expected_columns = [
            "From Date",
            "To Date",
            "Bank Accounts",
            "Cash-in-hand",
            "Sundry Creditors"
        ]

    # ----------------------------------------------
    # EBIT COLUMN NAMES
    # ----------------------------------------------

    elif report_type == "ebit":

        expected_columns = [
            "From Date",
            "To Date",
            "Net Profit",
            "Add: Interest",
            "EBIT"
        ]

    # ----------------------------------------------
    # HANDLE EMPTY DATA
    # ----------------------------------------------

    if source_df.empty:

        df = pd.DataFrame(
            columns=expected_columns
        )

    else:

        # Convert Particulars into separate columns
        df = source_df.pivot_table(
            index=[
                "From Date",
                "To Date"
            ],
            columns="Particulars",
            values="Amount",
            aggfunc="first"
        ).reset_index()

        df.columns.name = None

        # Maintain expected column order
        df = df.reindex(
            columns=expected_columns
        )

        # Sort by date
        df = df.sort_values(
            by="From Date",
            key=lambda col: pd.to_datetime(
                col,
                format="%d-%b-%Y"
            )
        ).reset_index(drop=True)

    # ==================================================
    # OPTIONAL DATABASE SAVE
    # ==================================================

    saved_to_database = False
    saved_table_name = None

    if file_name:

        save_dataframe_to_database(
            df=df,
            file_name=file_name
        )

        saved_to_database = True
        saved_table_name = file_name

    # ==================================================
    # RETURN JSON RESPONSE
    # ==================================================

    return {
        "status": "success",
        "report": report_id,
        "mode": mode,

        "start_date": start.strftime("%d-%b-%Y"),
        "end_date": end.strftime("%d-%b-%Y"),

        "total_requests": len(date_ranges),
        "total_source_records": len(all_rows),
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
            row_tag="EBITROW",
            value_tag="AMOUNT",

            report_type="ebit",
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
            row_tag="GROUPROW",
            value_tag="CLOSING_BALANCE",

            report_type="bs",
            file_name=file_name
        )

    except (ValueError, RuntimeError) as exc:

        return {
            "status": "error",
            "message": str(exc)
        }
