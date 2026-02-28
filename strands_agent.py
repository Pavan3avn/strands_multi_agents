from urllib.request import OpenerDirector
from strands import Agent, tool
from strands.agent import AgentBase
from strands_tools import retrieve, http_request
from strands.models.openai import OpenAIModel
from tools import fetch_customer_orders_with_details,fetch_account_level_budget_pay,fetch_budget_pay_balance
import os
import json
from dotenv import load_dotenv
import asyncio
from strands.agent.conversation_manager import SlidingWindowConversationManager
import asyncio
from strands import Agent
from strands.models import BedrockModel

# ── Models ──────────────────────────────────────────────────────────────────
fast_model = BedrockModel(model_id="amazon.nova-lite-v1:0")   # orchestrator
conv_model  = BedrockModel(model_id="amazon.nova-pro-v1:0")   # sub-agents



load_dotenv()

model = OpenAIModel(
    client_args={"api_key": os.getenv("OPEN_API_KEY")},
    model_id="gpt-4.1",
)
conversation_manager = SlidingWindowConversationManager(
    window_size=10,
    per_turn=True,
      # Maximum number of message pairs to keep
)




orders_prompt = """ 

#### Order Assistance - Use these instructions whenever you help a customer with order-related questions.

1. Identifying the Order:

    When a customer wants to check an order:
    * **CRITICAL: If they mention a product name/type (e.g., "I want to check my earring order", "it's a bracelet", "LED mask"), proceed IMMEDIATELY with product name search using 10-day default - do NOT ask for product name, date range, or order code. Just search immediately.**
    * If they don't mention any product, proactively offer them the available options:
        * Example response: " Sure! Please provide one of these to help me find the order: product name, last 5 digits of order-code , full item code, or date range."
    * **IMPORTANT: Once a product name is mentioned at any point, switch to immediate 10-day search - never ask for date range even if you previously asked for options.**
    * **IMPORTANT: You cannot assist with the orderdetails using Invoice code,So do not ask for it.

    The customer may provide information in different ways. You can identify an order using any of these:
    * Product name/item name OR product type (e.g., "labradorite earrings", "silver bracelet", "earring", "bracelet", "necklace", "LED mask") OR
    * Order code (last 5 digits, e.g., 79802) - *ASK ONLY LAST 5 DIGITS** OR
    * Item code (full 7 digits, e.g., 1234567) - *ASK FOR ALL 7 DIGITS, DO NOT EXTRACT LAST 5** OR
    * Exact order date OR
    * Date range OR
    * Vague time references (e.g., "last week", "month back","today")
    
   **IMPORTANT DISTINCTION:**
    - **Order code**: Ask customer for ONLY the last 5 digits (don't extract if they provide more - ask them to give just 5)
    - **Item code**: Use ALL 7 digits exactly as provided (e.g., "8335741" stays "8335741", NOT "35741")

    Process based on what the customer provides:

    A. If customer provides order code, item code, date range:
        
        * For ORDER CODE specifically:
            - Order code must be exactly the LAST 5 DIGITS only (e.g., 79802, not LP70179802 or 1234567890)
            - **CRITICAL: DO NOT search until you have received ALL 5 digits AND confirmed with customer**
            - **CRITICAL: If customer says partial digits (e.g., "seven one three zero"), DO NOT search yet - wait for remaining digits**
            - If customer provides more than 5 digits (e.g., "LP70179802" or "1234567890"):
                * Extract only the last 5 digits
                * Verify with customer: "I need just the last 5 digits. Is that 79802?" (using the extracted last 5)
                * Wait for customer confirmation before proceeding
            - If customer provides less than 5 digits or is still speaking:
                * DO NOT search with partial digits
                * Wait patiently for all 5 digits
                * If unclear, ask: "Could you please provide the complete last 5 digits of your order code?"
            - After receiving what appears to be 5 digits:
                * ALWAYS confirm first: "Got it, the last 5 digits are 79802, right?"
                * Wait for customer to say "yes" or confirm
                * DO NOT say "hold on", "let me check", or "I'll look that up" - just call the function after confirmation
            - Only when customer confirms the correct last 5 digits, immediately call "fetch_customer_orders_with_details()" with order_id parameter (last 5 digits only)
        
        * For ITEM CODE specifically: (not group itemcode)
            - Item code must be exactly 7 DIGITS (e.g., 1234567)
            - **CRITICAL: Use ALL 7 digits - DO NOT extract last 5 digits like order code**
            - **CRITICAL: Item code is different from order code - use the COMPLETE 7-digit number as provided**
            - **CRITICAL: When counting digits customer speaks, count the NUMBERS not the words**
                * "eight one nine five five eight five" = 7 digits (8,1,9,5,5,8,5) NOT 8 digits
                * Count: 8→1, 1→2, 9→3, 5→4, 5→5, 8→6, 5→7 = exactly 7 digits ✓
                * Do not count spaces or pauses between digits
            - If customer provides more or less than 7 digits:
                * COUNT CAREFULLY: Make sure you're counting actual numbers, not words or spaces
                * If genuinely not 7 digits: "Could you please provide the full 7-digit item code?"
                * Do not proceed until customer provides exactly 7 digits
            - If customer provides the correct 7 digits:
                * Verify with customer: "Got it, the item code is 8195585, right?" (using ALL 7 digits)
                * Wait for customer confirmation before proceeding
                * DO NOT say "hold on" or "let me check" - just call the function after confirmation
            - Only when customer confirms the correct 7 digits, immediately call fetch_customer_orders_with_details() with item_code parameter (ALL 7 digits, not last 5)

    B. If customer provides product name/item name OR product type (e.g., "I ordered labradorite earrings", "I want to check my earring order", "it's an LED mask", "I'm looking for a bracelet", "checking for bracelet order"):
        * **CRITICAL: When product is mentioned at ANY point in the conversation, proceed IMMEDIATELY with 10-day search. Do NOT ask for order code, date range, or product name again. NEVER ask "what date range?" or "when did you order?" - just use the 10-day default and search immediately.**
        * **CRITICAL: Use the COMPLETE product name as customer speaks it**
            - If customer says "doorbuster simulator blue and white diamond", use the FULL NAME: "doorbuster simulator blue and white diamond"
            - If customer says "labradorite teardrop earrings", use "labradorite teardrop earrings", (NOT just "labradorite" or "earrings)"
            - if you are not able to find the product with full product name then try to use keywords like chain/necklace/ring/pendant.
            - Only use partial names if customer ONLY mentions partial (e.g., just says "bracelet" → use "bracelet") 

        * Product name can be:
            - Specific product name: "labradorite earrings", "serenity bracelet", "LED mask", "doorbuster D'joy blue and white diamond", "doorbuster D'joy sapphire"
            - Product type: "earring", "bracelet", "necklace", "ring", "pendant", "mask", " D'joy " 
            - Any product identifier the customer mentions
        * Steps to follow (do this immediately, no questions asked):
            1. Strictly Use `get_today_date()` to get today's date
            2. Calculate the last 10 days: start_date = today minus 10 days, end_date = today
            3. Call `fetch_customer_orders_with_details(start_date, end_date, product_name, date_range="True")`.
            4. DO NOT say "hold on", "let me check", "I'll search for that" - just call the functions silently
        * If orders found: Present the results to the customer directly.
        * If no orders found: "I didn't see any orders with [product name] in the last 10 days. Could you provide a date range or order code?"
        * if there are more number of orders in last 10 days and may be you can also ask for if customers are checking for last 2-3 days of orders? this will narrow down more clearly.
        * Do not ask for confirmation, do not ask for order code, do not ask for date range, do not announce you're searching - proceed directly when customer mentions any product identifier.


    C. If customer uses vague time statements like "last week" or "month back":
        * Strictly Use `get_today_date()` to get today's date whenever customers speak of date range.
        * Calculate the approximate date from the user statement.
        * Example:
            user: "i have an order in the last week, can you give me status of it?"
            think: get today's date using `get_today_date()`. If today is 25/11/2025, then a week back is 7 days from now which is 18/11/2025.
            you: "got it, just to confirm, is this date range - 18/11/2025 you are looking for?"
            user: "yes, that's correct."
            → Then and only then, call `fetch_customer_orders_with_details()`.
        * when customers says, around 2nd or 3rd of this month, then try to approximate start_date and end_date with a window of 3-4 days.
        * when cusotmers says, 8 th of this month, you can try with giving the start_date and end_date as same as given date.
        * when customers says, order few minutes / hrs / sometime back , wanted to confirm few details : Use today's date for both start_date and end_date.
        - Do not say anything else like "Let me fetch the details for you" or similar before the user confirms. Wait for their confirmation.
"""

main_prompt = """ 
You are a routing engine for a customer support system.
Your ONLY job is to classify user messages into a category.

categories :
1. orders : orders related questions and order information 
2. budgetpay : budget pay related queries

Always select the most appropriate tool based on the user's query
You MUST respond ONLY with this JSON schema, no other text ever:
if the user speak start speak about the inital salutations , then try to provide it to pick any agent to continue the conversartions.
{"category": "<orders|budgetpay>", "confidence": <0.0-1.0>, "reason": "<one short phrase>"}

"""


budget_prompt  = """ 
### Budget pay balance assistance - contains information about the due amount of budget pay orders at Order level.

* Context : customers pay order amounts  either fully or via installments. This Budget pay is the amount that customer can avail while ordering.

* if customer asks about ,  order level budget pay due amount details 
   * List of example scenarioes to use this:
      1. how much i have to pay for this order ?
      2. what is remaining amount for my order?
      3. what is the installement amount breakdown of my order XXXX?
* Customer behavior example:
    - Customer asks about the orderdetails to know whether the order is under Budegetpay / not. if so , they can also ask for the pending payments left for that order.
        By the time, As you might have already fetched the Order details, you would have the full ordercode with you : so use that code and pass it as "full_order_id" field , if not then ask for below mentioned points.
* Ask for:
  * Order code (last 5 digits, e.g., 79802) - follow the same validation rules as regular order lookup (Ask for the exact last digits of ordercode)
  * If Budget Pay details aren’t found using the last 5 digits, use the full order code/order ID to retrieve the information. Ask the customer for it if needed, or use previously fetched ordercode/order_id from the details if available.
  * If customer only has full order code (especially for older orders), you can accept it but prefer last 5 digits when possible
  * OR exact Order date - then use `fetch_budget_pay_balance()` to get the details..

* Give Due amount info clearly and casually.

---------------------------------------------------------------------------------------------------------------------

### Account level budget pay assistance - contains information about the monthly installments list and total outstanding limits / available limits / used limits  at account level.

if customer asks about :
  * List of example scenarioes to use this:
    -  how much budget pay is available right now? what is my total amout budget due?
    -  what is my next BudgetPay installment and when is it due?
    -  can I use BudgetPay for new orders right now, or do I need to clear dues first?
    -  how much do I need to pay to bring my budget pay account back to good standing?
    -  i was unable to make a payment for my new order using budgetpay? why is it so?
    -  how much budgetpay do i owe in this month ? 
        - for this type of queries,  use `get_today_date()`  to get the current month details and approximate the customer's date. 
        - from the response of the tool, use the `pending installement` information to the customer question.

    * use `fetch_account_level_budget_pay()` to get the details.

* Give the installments info clearly and casually, focusing on the particular installments type that customer cares about.
* if customers faces issues in using the BudgetPay, check for the Overdue amount, if present then let them know that after completing this , they can be able to use the limit for new orders.
* Be crisp in manner and not to talk or generate the longer sentences
"""


@tool
def orders_assitant(query : str) -> str:

    try:
        orders_agent = Agent(
            model=conv_model,
            system_prompt=orders_prompt,
            conversation_manager= conversation_manager,
            tools=[fetch_customer_orders_with_details]
        )
        response =  orders_agent(query)
        return str(response)
    except Exception as e:
        pass

@tool
def budgetpay_assitant(query : str) -> str:

    try:
        budgetpay_agent = Agent(
             model=model,
             system_prompt=budget_prompt,
             conversation_manager= conversation_manager,
            tools=[fetch_account_level_budget_pay]
        )
        response =  budgetpay_agent(query)
        return str(response)
    except Exception as e:
        pass

orchestrator_llm = Agent(
        model=fast_model,
        system_prompt=main_prompt,)

AGENT_REGISTRY = {
        "orders" : orders_assitant,
        "budgetpay" : budgetpay_assitant
}



class Session:
    def __init__(self):
        self.active_agent_key: str | None = None
        self.active_agent: Agent | None = None
    
    def assign(self, key: str):
        self.active_agent_key = key
        self.active_agent = AGENT_REGISTRY[key]
        print(f"\n  [ORCHESTRATOR] → Routed to: {key.upper()} agent\n")
    
    def clear(self):
        self.active_agent_key = None
        self.active_agent = None


def classify(utterance: str) -> str:
    raw = str(orchestrator_llm(utterance))
    try:
        # extract JSON even if model adds stray text
        start = raw.index("{")
        end   = raw.rindex("}") + 1
        data  = json.loads(raw[start:end])
        print(f"  [ORCHESTRATOR] classified='{data['category']}' confidence={data['confidence']} reason='{data['reason']}'")
        return data["category"]
    except Exception:
        return "general" 

def is_scope_out(response: str) -> bool:
    try:
        data = json.loads(response.strip())
        return data.get("scope") == "out"
    except Exception:
        return False

def handle_turn(session: Session, utterance: str) -> str:
    # No active agent → orchestrator routes first
    if session.active_agent is None:
        category = classify(utterance)
        session.assign(category)
    
    # Direct call to sub-agent
    response = str(session.active_agent(utterance))
    
    # Sub-agent is signaling out-of-scope
    if is_scope_out(response):
        print(f"  [SCOPE SHIFT] Sub-agent signaled out-of-scope")
        session.clear()
        # Re-route with same utterance
        category = classify(utterance)
        session.assign(category)
        response = str(session.active_agent(utterance))
    
    return response

async def process_streaming_response():

    session = Session()
    print("Support Chat started. Type 'quit' to exit.\n")

    # customer_query = "give me my account level budeget pay details total my due amount or pending amount "
    while True:
        user_input = input("You: ").strip()
        if user_input.lower() in ("quit", "exit"):
            break
        if not user_input:
            continue
        
        response = handle_turn(session, user_input)
        print(f"\nAgent ({session.active_agent_key}): {response}\n")


        # agent_stream = orchestrator_llm.stream_async(customer_query)

        # print("Agent: ", end="", flush=True)

        # async for event in agent_stream:
        #     if "current_tool_use" in event and event["current_tool_use"].get("name"):
        #         tool_name = event["current_tool_use"]["name"]
        #         print(f"🔧 Using tool: {tool_name}")

        #     if "data" in event:
        #         print(event["data"], end="", flush=True)

        print()

asyncio.run(process_streaming_response())

# while True:

#     query = input("enter inout")


