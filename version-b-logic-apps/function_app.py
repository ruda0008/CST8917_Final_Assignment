"""
CST8917 Final Project – Version B: Expense Validation Azure Function
Called by the Logic App via HTTP to validate incoming expense requests.

This is intentionally a thin, stateless function. All orchestration logic
lives in the Logic App; this function is a pure validation service.
"""

import json
import logging

import azure.functions as func

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)

VALID_CATEGORIES = ["travel", "meals", "supplies", "equipment", "software", "other"]


# ═══════════════════════════════════════════════════════════════════════════════
# HTTP endpoint called by Logic App: POST /api/validate-expense
# Input:  JSON expense object (same schema as Version A)
# Output: { "valid": true } or { "valid": false, "error": "..." }
#
# NOTE: Always returns HTTP 200. The Logic App checks the JSON body
#       to decide which branch to follow, NOT the HTTP status code.
# ═══════════════════════════════════════════════════════════════════════════════

@app.route(route="validate-expense", methods=["POST"])
def validate_expense(req: func.HttpRequest) -> func.HttpResponse:
    logging.info("validate_expense called")

    try:
        expense = req.get_json()
    except ValueError:
        return _json_response({"valid": False, "error": "Request body must be valid JSON"})

    # ── Required-field check ────────────────────────────────────────────────
    required_fields = [
        "employee_name",
        "employee_email",
        "amount",
        "category",
        "description",
        "manager_email",
    ]

    for field in required_fields:
        value = expense.get(field)
        if value is None or str(value).strip() == "":
            return _json_response(
                {"valid": False, "error": f"Missing required field: '{field}'"}
            )

    # ── Category check ──────────────────────────────────────────────────────
    if expense["category"] not in VALID_CATEGORIES:
        return _json_response({
            "valid": False,
            "error": (
                f"Invalid category '{expense['category']}'. "
                f"Valid categories: {', '.join(VALID_CATEGORIES)}"
            ),
        })

    # ── Amount check ────────────────────────────────────────────────────────
    try:
        amount = float(expense["amount"])
        if amount <= 0:
            raise ValueError()
    except (ValueError, TypeError):
        return _json_response({"valid": False, "error": "Field 'amount' must be a positive number."})

    logging.info(
        f"Validation PASSED | Employee: {expense['employee_name']} "
        f"| Amount: ${amount} | Category: {expense['category']}"
    )
    return _json_response({"valid": True, "amount": amount})


# ─── Helper ───────────────────────────────────────────────────────────────────

def _json_response(body: dict, status_code: int = 200) -> func.HttpResponse:
    return func.HttpResponse(
        json.dumps(body),
        status_code=status_code,
        mimetype="application/json",
    )
