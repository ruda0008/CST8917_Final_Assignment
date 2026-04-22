# CST8917 Final Project – Expense Approval Workflow: Dual Implementation

| Field          | Value                                          |
|----------------|------------------------------------------------|
| **Name**       | Aryan Rudani                               |
| **Course**     | CST8917 – Serverless Applications, Winter 2026 |
| **Project**    | Compare & Contrast – Dual Orchestration        |
| **Date**       | April 21 2026                                     |

---

## Repository Structure

```
CST8917-FinalProject-YourName/
├── README.md
├── version-a-durable-functions/
│   ├── function_app.py              # All orchestrator, activity, and client functions
│   ├── requirements.txt
│   ├── host.json
│   ├── local.settings.example.json  # Safe to commit – no real secrets
│   └── test-durable.http            # All 6 test scenarios
├── version-b-logic-apps/
│   ├── function_app.py              # Validation Azure Function (called by Logic App)
│   ├── requirements.txt
│   ├── host.json
│   ├── local.settings.example.json
│   ├── test-expense.http            # Service Bus message payloads
│   └── screenshots/                 # Run history, emails, topic counts
└── presentation/
    ├── slides.pptx
    └── video-link.md
``` 

---

## Video Link- https://youtu.be/d8iuV930KAg

## Version A Summary – Azure Durable Functions

### Architecture

The implementation uses the Python v2 programming model with `df.DFApp`. All functions live in a single `function_app.py`.

**Functions:**
- `expense_orchestrator` — orchestrator that controls the full state machine
- `validate_expense` — activity that checks required fields and business rules
- `request_manager_approval` — activity that logs the approval request (in production: sends email with approve/reject links)
- `send_notification` — activity that logs the outcome notification (in production: sends email to employee)
- `http_start` — HTTP client function (`POST /api/expenses`) that starts a new orchestration
- `manager_decision` — HTTP client function (`POST /api/expenses/{id}/decision`) that raises the `ManagerDecision` external event

### Design Decisions

**Human Interaction Pattern:** Implemented using `wait_for_external_event("ManagerDecision")` combined with `create_timer()`. `task_any()` races them whoever fires first wins. The timer is cancelled if the manager responds before it fires.

**Timeout:** Set to 2 minutes for local testing (change `APPROVAL_TIMEOUT_MINUTES` to 1440 for 24-hour production behavior).

### Challenges

- Timer cancellation requires checking `timeout_task.is_completed` before calling `.cancel()` calling it on an already-completed task raises an exception.
- Local development requires Azurite running as the storage emulator the Durable Functions extension uses Azure Storage for its event sourcing log.

---

## Version B Summary – Logic Apps + Service Bus

### Architecture

**Azure Resources:**
- **Service Bus Namespace** with:
  - Queue: `expense-requests` (incoming expense submissions)
  - Topic: `expense-outcomes` with three filtered subscriptions:
    - `approved-sub` — filter: `status = 'approved'`
    - `rejected-sub` — filter: `status = 'rejected'`
    - `escalated-sub` — filter: `status = 'escalated'`
- **Azure Function App** — runs the `validate-expense` HTTP function (called by Logic App)
- **Logic App (Consumption tier)** — orchestrates the full workflow visually

### Logic App Workflow (Summarized)

1. **Trigger:** "When a message is received in a Service Bus queue" (`expense-requests`)
2. **Parse JSON** using the expense schema
3. **HTTP action** → calls `validate-expense` Azure Function
4. **Condition:** `valid` = true?
   - **No:** Complete SB message, send outcome message to topic with `status = 'rejected'`, notify employee
   - **Yes:** Continue
5. **Condition:** `amount` < 100?
   - **Yes:** Complete SB message, send to topic with `status = 'approved'`, notify employee
   - **No:** Continue to manager approval
6. **Office 365 "Send approval email"** — sends an email to `manager_email` with Approve/Reject buttons. Logic Apps natively waits for the response (blocks the run).
7. **Condition:** Manager response = "Approve"?
   - **Approve:** Complete SB message, topic message with `status = 'approved'`, notify employee
   - **Reject:** Complete SB message, topic message with `status = 'rejected'`, notify employee
8. **Timeout:** Configured on the "Send approval email" action (Logic Apps allows setting a response deadline). On timeout, complete SB message, topic message with `status = 'escalated'`, notify employee

### Approach for Manager Approval

The Logic Apps "Send approval email" (Office 365 Outlook connector) is the most natural approach for this platform. It sends an email with built-in Approve/Reject buttons and a configurable deadline, then routes to a Condition action based on the response. This eliminates the need for a custom HTTP callback mechanism.

### Challenges

- Service Bus topic subscriptions require SQL filter rules — these must be created via ARM template or CLI since the Portal UI is non-obvious.
- Logic Apps "Send approval email" requires an Office 365 connection — setting up the OAuth connection the first time requires clicking through the Azure Portal UI.
- Debugging failed runs requires the Logic App run history — there is no local equivalent of `func start` for Logic Apps.

---

## Comparison Analysis

### 1. Development Experience

Durable Functions took longer to get started. Setting up Azurite, understanding the `df.DFApp` model, and figuring out why you can't use `datetime.utcnow()` inside an orchestrator all added friction upfront. But once that was sorted, writing the actual logic felt normal it's just Python. I could read the orchestrator top to bottom and know exactly what it was doing at every step.

Logic Apps was faster to get the first run working. Dragging actions into the designer and connecting them is straightforward. The issue showed up when something broke. Debugging a failed condition means digging through JSON run history, figuring out what expression evaluated to what, and redeploying to test again. There's no local run, no debugger, no quick feedback loop. A typo in an expression like `@body('HTTP')['valid']` silently fails with a confusing error.

Durable Functions took more effort up front but was easier to reason about. Logic Apps got me to a demo faster but made fixing bugs genuinely painful.

### 2. Testability

With Durable Functions I ran all six scenarios locally using `func start` and a `.http` file. The whole thing took under five minutes and didn't touch Azure at all. Each activity is also a plain Python function, so you could write unit tests for them with `pytest` if needed.

Logic Apps has no local testing option. Every change means deploying to Azure, waiting a few minutes, sending a test message, and checking the Portal. That cycle gets old fast. I couldn't automate the six scenarios the same way — each one had to be triggered manually.

This was the biggest practical difference between the two. Iteration speed on Durable Functions was just much faster.

### 3. Error Handling

In Durable Functions you use standard Python `try/except` in the orchestrator and `RetryOptions` on each activity call. You decide exactly what to retry, how many times, and what to do when it fails. It behaves exactly like you'd expect Python to behave.

In Logic Apps, error handling is done through "Run after" settings on each action — you configure whether an action runs after success, failure, timeout, or some combination. It works, but it's not intuitive. You can't branch on the type of exception, and wiring it up correctly adds a lot of visual noise to the designer. I also ran into a specific issue: when the approval email times out, Logic Apps sets the action status to `TimedOut`, not `Failed` — so the error handling I set up for `Failed` didn't catch it and I had to rewire it.

### 4. Human Interaction Pattern

This is where Durable Functions really stands out. `wait_for_external_event()` combined with `create_timer()` and `task_any()` is about 10 lines of code and does exactly what it says. The state is saved to Azure Storage after every `yield`, so if the process restarts while waiting for the manager, it picks up right where it left off. The manager decision is a clean HTTP endpoint you can call with any tool.

Logic Apps uses the "Send approval email (V2)" connector, which handles the waiting internally. It's convenient — you don't have to build the waiting mechanism yourself. But you also can't see how it works, can't test the timeout locally, and if it fails mid-wait the recovery path is unclear. For a business user it's great. For a developer who wants to understand and control what's happening, it's frustrating.

### 5. Observability

Durable Functions logs to Application Insights and also exposes a status API per instance. You can hit `GET /runtime/webhooks/durabletask/instances/{id}` and see the full history of every activity, its input, output, and how long it took. Very useful when something goes wrong.

Logic Apps shows run history in the Portal with a visual breakdown of each action. You can click any action and see exactly what it received and returned. For non-developers this is genuinely easier to read than App Insights logs. The gap is when something fails before it even gets to the Logic App  a message stuck in the Service Bus queue won't show up in run history at all, so you have to check Service Bus Explorer separately.

Both are solid. Durable Functions is better for developers, Logic Apps is better for business teams.

### 6. Cost

Assumptions: Durable Functions on Consumption plan, ~4 activities per run at 500ms each. Logic Apps on Consumption plan, ~6 actions per run. Service Bus Standard tier.

**At 100 expenses/day (~3,000/month):**

| | Version A | Version B |
|---|---|---|
| Compute | ~$0.05 | ~$0.90 |
| Storage / Service Bus | ~$0.02 | ~$0.01 |
| **Total** | **~$0.07/month** | **~$0.91/month** |

**At 10,000 expenses/day (~300,000/month):**

| | Version A | Version B |
|---|---|---|
| Compute | ~$1.50 | ~$90.00 |
| Storage / Service Bus | ~$0.50 | ~$9.00 |
| **Total** | **~$2.00/month** | **~$99.00/month** |

Logic Apps charges per action execution, so cost scales linearly with every step in the workflow. At high volume that adds up fast. Durable Functions charges for execution time, which is much cheaper. At 10,000 expenses/day, Logic Apps costs roughly 50× more.

---

## Recommendation

I'd pick **Durable Functions** for production.

The two main reasons are testability and cost. Being able to test all six scenarios locally in minutes without deploying to Azure and without racking up cloud costs is a real advantage when you're actively building and fixing things. Any workflow that handles money is going to go through a lot of iterations. Durable Functions makes that fast, Logic Apps makes it slow.

At scale the cost difference is too large to ignore. $2/month vs $99/month at 10,000 expenses/day isn't a small gap.

The Human Interaction pattern is also just more solid in Durable Functions. The wait-for-event + timer approach is explicit, checkpointed, and resilient. The Logic Apps approval connector works, but it's a black box - when something goes wrong you have limited options for debugging or recovery.

That said, Logic Apps makes sense when the team building it isn't developers. The visual designer is genuinely easier to read and modify without writing code. If the workflow owner is in operations or finance and needs to tweak logic without a developer involved, Logic Apps is the right call. It also makes sense for low-volume internal tools where the per-action cost doesn't matter and the built-in connectors save significant integration work.

---

## References

- Microsoft. (2024). *Durable Functions overview*. https://learn.microsoft.com/en-us/azure/azure-functions/durable/durable-functions-overview
- Microsoft. (2024). *Human interaction in Durable Functions*. https://learn.microsoft.com/en-us/azure/azure-functions/durable/durable-functions-phone-verification
- Microsoft. (2024). *Azure Logic Apps documentation*. https://learn.microsoft.com/en-us/azure/logic-apps/
- Microsoft. (2024). *Azure Service Bus documentation*. https://learn.microsoft.com/en-us/azure/service-bus-messaging/
- Microsoft. (2024). *Azure Pricing Calculator*. https://azure.microsoft.com/en-ca/pricing/calculator/
- Microsoft. (2024). *Logic Apps pricing*. https://azure.microsoft.com/en-ca/pricing/details/logic-apps/
- Microsoft. (2024). *Azure Functions pricing*. https://azure.microsoft.com/en-ca/pricing/details/functions/
- Microsoft. (2024). *Azure Service Bus pricing*. https://azure.microsoft.com/en-ca/pricing/details/service-bus/

---

## AI Disclosure

This project used Claude (Anthropic) as an AI tool. Specifically:
- AI was used to generate the initial boilerplate for `function_app.py` (both versions), which was then reviewed, modified, and tested by me.
- AI was used to structure and draft portions of the README comparison analysis, which was then edited to reflect my actual testing experience.
- All architectural decisions, test execution, debugging, and Azure resource configuration were done by me personally.
- All code was reviewed and understood before submission no code was submitted without being read and verified.

As required by the AI policy, this disclosure is explicit and complete.
