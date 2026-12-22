
from fastapi import FastAPI, Query, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from typing import Literal

import repo


app = FastAPI(
    title="Tally Reports API",
    version="1.0.0"
)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def home():

    return {
        "status": "success",
        "message": "Tally Reports API is running"
    }


# ==================================================
# 1. EBIT INTEREST REPORT
# ==================================================

@app.post("/ebit-interest-report/")
def ebit_interest_report(

    file_name: str | None = Query(None),

    start_date: str = Query("1-Apr-2025"),

    end_date: str = Query("1-Mar-2026"),

    mode: Literal["single", "loop"] = Query("single")

):

    try:

        result = repo.get_ebit_interest_report(
            start_date=start_date,
            end_date=end_date,
            mode=mode,
            file_name=file_name
        )

        if result.get("status") == "error":

            raise HTTPException(
                status_code=400,
                detail=result["message"]
            )

        return result

    except FileExistsError as exc:

        raise HTTPException(
            status_code=409,
            detail=str(exc)
        )


# ==================================================
# 2. SELECTED BS BALANCES
# ==================================================

@app.post("/selected-bs-balances/")
def selected_bs_balances(

    file_name: str | None = Query(None),

    start_date: str = Query("1-Apr-2025"),

    end_date: str = Query("1-Mar-2026"),

    mode: Literal["single", "loop"] = Query("single")

):

    try:

        result = repo.get_selected_bs_balances(
            start_date=start_date,
            end_date=end_date,
            mode=mode,
            file_name=file_name
        )

        if result.get("status") == "error":

            raise HTTPException(
                status_code=400,
                detail=result["message"]
            )

        return result

    except FileExistsError as exc:

        raise HTTPException(
            status_code=409,
            detail=str(exc)
        )
# Paste this at the END of main.py

# ==================================================
# 3. DPO REPORT
# ==================================================

@app.post("/dpo-report/")
def dpo_report(

    file_name: str | None = Query(None),

    start_date: str = Query("1-Apr-2025"),

    end_date: str = Query("31-Mar-2026"),

    mode: Literal["single", "loop"] = Query("single")

):

    try:

        result = repo.get_dpo_report(
            start_date=start_date,
            end_date=end_date,
            mode=mode,
            file_name=file_name
        )

        if result.get("status") == "error":

            raise HTTPException(
                status_code=400,
                detail=result["message"]
            )

        return result

    except FileExistsError as exc:

        raise HTTPException(
            status_code=409,
            detail=str(exc)
        )