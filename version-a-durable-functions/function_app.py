"""
CST8917 Final Project – Version A: Expense Approval using Azure Durable Functions
Python v2 programming model

Patterns demonstrated:
  - Orchestrator / Activity / Client functions
  - Human Interaction pattern (wait_for_external_event)
  - Durable timer for automatic escalation on timeout
  - Activity chaining: validate → request approval → notify
"""

import json 
import logging
import os
import smtplib
from datetime import timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import azure.durable_functions as df
import azure.functions as func

# ─── Email helper ─────────────────────────────────────────────────────────────
def _send_email(to: str, subject: str, html_body: str) -> None:
    """Send an email via Gmail SMTP. Requires GMAIL_SENDER and GMAIL_APP_PASSWORD
    in application settings. Logs a warning and continues if credentials are missing."""
    sender   = os.environ.get("GMAIL_SENDER")
    password = os.environ.get("GMAIL_APP_PASSWORD")

    if not sender or not password:
        logging.warning("[EMAIL] GMAIL_SENDER or GMAIL_APP_PASSWORD not set — skipping send.")
        return

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"]    = sender
    msg["To"]      = to
    msg.attach(MIMEText(html_body, "html"))

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(sender, password)
            server.sendmail(sender, to, msg.as_string())
        logging.info(f"[EMAIL] Sent '{subject}' → {to}")
    except Exception as exc:
        logging.error(f"[EMAIL] Failed to send email to {to}: {exc}")

# ─── App initialisation ───────────────────────────────────────────────────────
myApp = df.DFApp(http_auth_level=func.AuthLevel.ANONYMOUS)

# ─── Constants ────────────────────────────────────────────────────────────────
VALID_CATEGORIES = ["travel", "meals", "supplies", "equipment", "software", "other"]
# Set to 2 minutes for local testing of escalation scenario.
# Change to 1440 (24 hours) before deploying to production.
APPROVAL_TIMEOUT_MINUTES = 2


# ═══════════════════════════════════════════════════════════════════════════════
# ORCHESTRATOR FUNCTION
# Controls the full workflow state machine. Must be deterministic – no I/O here.
# ═══════════════════════════════════════════════════════════════════════════════

@myApp.orchestration_trigger(context_name="context")
def expense_orchestrator(context: df.DurableOrchestrationContext):
    expense = context.get_input()

    # ── Step 1: Validate input ──────────────────────────────────────────────
    validation = yield context.call_activity("validate_expense", expense)

    if not validation["valid"]:
        final = {
            "status": "rejected",
            "reason": validation["error"],
            "expense": expense,
        }
        yield context.call_activity("send_notification", final)
        return final

    amount = float(expense["amount"])

    # ── Step 2: Auto-approve expenses under $100 ───────────────────────────
    if amount < 100:
        final = {
            "status": "approved",
            "reason": "Auto-approved: amount is under $100 — no manager required.",
            "expense": expense,
        }
        yield context.call_activity("send_notification", final)
        return final

    # ── Step 3: Request manager approval (Human Interaction Pattern) ────────
    yield context.call_activity(
        "request_manager_approval",
        {"expense": expense, "instance_id": context.instance_id},
    )

    # Wait for external event OR timer – whichever fires first
    deadline = context.current_utc_datetime + timedelta(minutes=APPROVAL_TIMEOUT_MINUTES)
    approval_task = context.wait_for_external_event("ManagerDecision")
    timeout_task = context.create_timer(deadline)

    winner = yield context.task_any([approval_task, timeout_task])

    if winner == timeout_task:
        # Timer fired first → escalate
        final = {
            "status": "escalated",
            "reason": (
                f"Auto-approved and flagged as escalated: manager did not respond "
                f"within {APPROVAL_TIMEOUT_MINUTES} minute(s)."
            ),
            "expense": expense,
        }
    else:
        # Manager responded – cancel the pending timer to avoid side-effects
        if not timeout_task.is_completed:
            timeout_task.cancel()

        decision = approval_task.result
        # The Durable Functions Python SDK deserialises external event data as
        # a JSON string rather than a dict. Parse it if that's the case.
        if isinstance(decision, str):
            decision = json.loads(decision)
        comment = decision.get("comment", "No comment provided")

        if decision.get("approved", False):
            final = {
                "status": "approved",
                "reason": f"Approved by manager. Comment: {comment}",
                "expense": expense,
            }
        else:
            final = {
                "status": "rejected",
                "reason": f"Rejected by manager. Comment: {comment}",
                "expense": expense,
            }

    # ── Step 4: Notify employee ─────────────────────────────────────────────
    yield context.call_activity("send_notification", final)
    return final


# ═══════════════════════════════════════════════════════════════════════════════
# ACTIVITY: validate_expense
# Validates required fields and business rules.
# ═══════════════════════════════════════════════════════════════════════════════

@myApp.activity_trigger(input_name="expense")
def validate_expense(expense: dict) -> dict:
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
            return {"valid": False, "error": f"Missing required field: '{field}'"}

    if expense["category"] not in VALID_CATEGORIES:
        return {
            "valid": False,
            "error": (
                f"Invalid category '{expense['category']}'. "
                f"Valid categories: {', '.join(VALID_CATEGORIES)}"
            ),
        }

    try:
        amount = float(expense["amount"])
        if amount <= 0:
            raise ValueError("Amount must be positive")
    except (ValueError, TypeError):
        return {"valid": False, "error": "Field 'amount' must be a positive number."}

    return {"valid": True}


# ═══════════════════════════════════════════════════════════════════════════════
# ACTIVITY: request_manager_approval
# Sends the manager an email with approve/reject links.
# In this implementation we log the decision URL; in production integrate
# SendGrid, Azure Communication Services, or Office 365.
# ═══════════════════════════════════════════════════════════════════════════════

@myApp.activity_trigger(input_name="payload")
def request_manager_approval(payload: dict) -> bool:
    expense     = payload["expense"]
    instance_id = payload["instance_id"]

    # Build the base URL for the decision endpoint.
    # On Azure this comes from WEBSITE_HOSTNAME; locally fall back to localhost.
    hostname     = os.environ.get("WEBSITE_HOSTNAME", "localhost:7071")
    scheme       = "https" if "azurewebsites" in hostname else "http"
    function_key = os.environ.get("FUNCTION_KEY", "")
    key_param    = f"?code={function_key}" if function_key else ""
    decision_url = f"{scheme}://{hostname}/api/expenses/{instance_id}/decision{key_param}"

    logging.info("=" * 60)
    logging.info("[MANAGER APPROVAL REQUEST]")
    logging.info(f"  To      : {expense['manager_email']}")
    logging.info(f"  Employee: {expense['employee_name']} <{expense['employee_email']}>")
    logging.info(f"  Amount  : ${expense['amount']}  |  Category: {expense['category']}")
    logging.info(f"  Desc    : {expense['description']}")
    logging.info(f"  Decision: POST {decision_url}")
    logging.info(f"  Timeout : {APPROVAL_TIMEOUT_MINUTES} minute(s) from now")
    logging.info("=" * 60)

    html = f"""
    <html><body style="font-family:Arial,sans-serif;max-width:600px;margin:auto;">
      <h2 style="color:#0078D4;">Expense Approval Required</h2>
      <p>An expense has been submitted that requires your approval.</p>
      <table style="border-collapse:collapse;width:100%;">
        <tr><td style="padding:8px;background:#f3f7fb;font-weight:bold;">Employee</td>
            <td style="padding:8px;">{expense['employee_name']} &lt;{expense['employee_email']}&gt;</td></tr>
        <tr><td style="padding:8px;background:#f3f7fb;font-weight:bold;">Amount</td>
            <td style="padding:8px;font-size:1.2em;color:#0078D4;"><strong>${expense['amount']}</strong></td></tr>
        <tr><td style="padding:8px;background:#f3f7fb;font-weight:bold;">Category</td>
            <td style="padding:8px;">{expense['category']}</td></tr>
        <tr><td style="padding:8px;background:#f3f7fb;font-weight:bold;">Description</td>
            <td style="padding:8px;">{expense['description']}</td></tr>
        <tr><td style="padding:8px;background:#f3f7fb;font-weight:bold;">Timeout</td>
            <td style="padding:8px;">{APPROVAL_TIMEOUT_MINUTES} minute(s) — no response = escalated</td></tr>
      </table>
      <br>
      <p style="color:#555;">To respond, send a POST request to:</p>
      <pre style="background:#1e293b;color:#50e6ff;padding:12px;border-radius:6px;font-size:12px;">
POST {decision_url}
Content-Type: application/json

{{"approved": true,  "comment": "Approved — valid business expense."}}
  -- OR --
{{"approved": false, "comment": "Rejected — reason here."}}</pre>
      <p style="color:#888;font-size:12px;">This is an automated message from the CST8917 Expense Approval System (Version A: Durable Functions).</p>
    </body></html>
    """

    _send_email(
        to      = expense["manager_email"],
        subject = f"[Action Required] Expense Approval: ${expense['amount']} – {expense['employee_name']}",
        html_body = html,
    )
    return True


# ═══════════════════════════════════════════════════════════════════════════════
# ACTIVITY: send_notification
# Emails the employee with the final outcome.
# ═══════════════════════════════════════════════════════════════════════════════

@myApp.activity_trigger(input_name="result")
def send_notification(result: dict) -> bool:
    expense = result["expense"]
    status = result["status"].upper()
    reason = result["reason"]

    # Use .get() with fallbacks — validation-failure expenses may be missing fields
    name = expense.get("employee_name", "Unknown")
    email = expense.get("employee_email", "unknown@example.com")
    amount = expense.get("amount", "N/A")
    category = expense.get("category", "N/A")

    logging.info("=" * 60)
    logging.info("[EMPLOYEE NOTIFICATION]")
    logging.info(f"  To     : {name} <{email}>")
    logging.info(f"  Status : {status}")
    logging.info(f"  Reason : {reason}")
    logging.info(f"  Amount : ${amount}  |  Category: {category}")
    logging.info("=" * 60)

    # Colour and label for each outcome
    status_cfg = {
        "APPROVED":  {"color": "#107C10", "label": "Approved",  "icon": "✓"},
        "REJECTED":  {"color": "#C50F1F", "label": "Rejected",  "icon": "✗"},
        "ESCALATED": {"color": "#CA5010", "label": "Escalated", "icon": "⏱"},
    }
    cfg = status_cfg.get(status, {"color": "#334155", "label": status, "icon": "•"})

    html = f"""
    <html><body style="font-family:Arial,sans-serif;max-width:600px;margin:auto;">
      <h2 style="color:{cfg['color']};">{cfg['icon']} Expense {cfg['label']}</h2>
      <table style="border-collapse:collapse;width:100%;">
        <tr><td style="padding:8px;background:#f3f7fb;font-weight:bold;">Status</td>
            <td style="padding:8px;color:{cfg['color']};font-weight:bold;">{cfg['label']}</td></tr>
        <tr><td style="padding:8px;background:#f3f7fb;font-weight:bold;">Amount</td>
            <td style="padding:8px;">${amount}</td></tr>
        <tr><td style="padding:8px;background:#f3f7fb;font-weight:bold;">Category</td>
            <td style="padding:8px;">{category}</td></tr>
        <tr><td style="padding:8px;background:#f3f7fb;font-weight:bold;">Reason</td>
            <td style="padding:8px;">{reason}</td></tr>
      </table>
      <p style="color:#888;font-size:12px;margin-top:20px;">
        This is an automated message from the CST8917 Expense Approval System (Version A: Durable Functions).
      </p>
    </body></html>
    """

    _send_email(
        to        = email,
        subject   = f"Expense {cfg['label']} – ${amount} ({category})",
        html_body = html,
    )
    return True


# ═══════════════════════════════════════════════════════════════════════════════
# CLIENT: http_start  (POST /api/expenses)
# Accepts an expense JSON body and starts a new orchestration instance.
# ═══════════════════════════════════════════════════════════════════════════════

@myApp.route(route="expenses", methods=["POST"])
@myApp.durable_client_input(client_name="client")
async def http_start(
    req: func.HttpRequest, client: df.DurableOrchestrationClient
) -> func.HttpResponse:
    try:
        expense = req.get_json()
    except ValueError:
        return func.HttpResponse(
            json.dumps({"error": "Request body must be valid JSON"}),
            status_code=400,
            mimetype="application/json",
        )

    instance_id = await client.start_new("expense_orchestrator", None, expense)
    logging.info(f"Started orchestration. Instance ID: {instance_id}")

    # Returns 202 with statusQueryGetUri, sendEventPostUri, terminatePostUri, etc.
    return client.create_check_status_response(req, instance_id)


# ═══════════════════════════════════════════════════════════════════════════════
# CLIENT: manager_decision  (POST /api/expenses/{instance_id}/decision)
# HTTP endpoint that simulates a manager clicking Approve or Reject.
# Body: { "approved": true/false, "comment": "optional note" }
# ═══════════════════════════════════════════════════════════════════════════════

@myApp.route(route="expenses/{instance_id}/decision", methods=["POST"])
@myApp.durable_client_input(client_name="client")
async def manager_decision(
    req: func.HttpRequest, client: df.DurableOrchestrationClient
) -> func.HttpResponse:
    instance_id = req.route_params.get("instance_id")

    try:
        decision = req.get_json()
    except ValueError:
        return func.HttpResponse(
            json.dumps({"error": "Request body must be valid JSON"}),
            status_code=400,
            mimetype="application/json",
        )

    # Guard: only raise the event if the orchestration is still waiting
    status = await client.get_status(instance_id)
    if status is None:
        return func.HttpResponse(
            json.dumps({"error": f"No orchestration found with ID: {instance_id}"}),
            status_code=404,
            mimetype="application/json",
        )

    runtime_status = str(status.runtime_status)
    if "Running" not in runtime_status and "Pending" not in runtime_status:
        return func.HttpResponse(
            json.dumps({
                "error": f"Orchestration '{instance_id}' is not waiting for a decision. "
                         f"Current status: {runtime_status}"
            }),
            status_code=409,
            mimetype="application/json",
        )

    await client.raise_event(instance_id, "ManagerDecision", decision)
    logging.info(f"Raised ManagerDecision event for instance {instance_id}: {decision}")

    return func.HttpResponse(
        json.dumps({
            "message": "Decision recorded successfully.",
            "instance_id": instance_id,
            "decision": decision,
        }),
        status_code=200,
        mimetype="application/json",
    )
