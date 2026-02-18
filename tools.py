import asyncio
import json
import aiohttp
import copy
import os
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any
from cache_manager import get_cache_manager
# from tools.rag import search_knowledge_base
from settings import settings
from timezone_utils import today_local
from datetime import datetime, date
from calendar import monthrange
import logging
import aiofiles
from strands import tool

logger = logging.getLogger("ORDER_TOOLS")



async def get_access_token() -> str:
    """Get API access token"""
    
    
    url = settings.token_url
    headers = {"accept": "*/*", "Content-Type": "application/json"}
    payload = {
        "username": settings.api_username,
        "password": settings.api_password
    }
    
    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, json=payload) as response:
            if response.status == 200:
                data = await response.json()
                token = data.get("Data")
                
                if not token:
                    raise Exception("No token in response")
                
                # Store in environment for current process
                os.environ["bearer_token"] = token
                logger.info("Access token retrieved successfully")
                return token
            else:
                error_text = await response.text()
                raise Exception(f"Token request failed {response.status}: {error_text}")


def clean_order_data(order: dict, order_info: dict, category: str) -> dict:
    """Clean and format order data"""


    def normalize_order_date(date_str: str) -> str | None:
        if not date_str:
            return None

        formats = [
            "%Y-%m-%dT%H:%M:%S.%f",  # already correct (02 → 020000)
            "%Y-%m-%dT%H:%M:%S",     # no fraction
            "%m/%d/%Y %H:%M:%S",     # legacy header format
        ]

        for fmt in formats:
            try:
                dt = datetime.strptime(date_str, fmt)
                return dt.strftime("%Y-%m-%dT%H:%M:%S") 
            except ValueError:
                continue
        return date_str

    def get_carrier(url):
        if not url:  
            return None
        if "carrier=" not in url:
            return None
        return url.split("carrier=")[-1].split("&")[0]
    
    def safe_parse_delivery_date(raw_delivery_date):

        if not raw_delivery_date:
            return None

        try:
            return datetime.strptime(
                raw_delivery_date, "%m/%d/%Y %H:%M:%S"
            ).strftime("%Y-%m-%d")
        except (ValueError, TypeError):
            logger.debug(f"No delivery date : {ValueError} ")
            return None

    def get_auction_info( type ) :
        if type:
            return "if the shipping charges are levied on the products bought in auction, they will be refunded once order is invoiced"

    def normalize_bp(type, paymentmode) :
        if type :
            return f"This order is Budgetpay order and payment mode is {paymentmode}"
        return "It is not a Budget pay order"

    header = None
    data_rows = order_info.get("Data") or []

    if data_rows:
        header = data_rows[0]  

    if category == "orders":
        order_date_raw = order.get("OrderDate") if isinstance(order, dict) else None
        header_date_raw = header.get("OrderDate") if header else None

        if isinstance(order_date_raw, str):
            order_date = normalize_order_date(order_date_raw)
        elif isinstance(header_date_raw, str):
            order_date = normalize_order_date(header_date_raw)
        else:
            logger.warning(
                "Invalid OrderDate values: order=%r header=%r",
                order_date_raw,
                header_date_raw,
                )
            order_date = None
            order_date  = order.get("OrderDate")

        paymentmode = header.get("PaymentMode") if header else None
        is_budget_pay = header.get("IsBudgetPayOrder") if header else None


        cleaned = {
            "SalesOrderCode": (header.get("SalesOrderCode") if header else None) or order.get("SalesOrderCode"),
            "OrderStatus": (header.get("OrderStatus") if header else None) or order.get("OrderStatus"),
            "OrderDate":  order_date,
            "TotalGrossAmount": (header.get("TotalGrossAmount") if header else None) or order.get("TotalGrossAmount"),
            "items": [],
            "LastCardDigit" : (header.get("LastCardDigit") if header else None),
            "PaymentMode" : paymentmode,
            "IsBudgetPayOrder" : normalize_bp(is_budget_pay, paymentmode),
            "TotalShippingcharges_forthis_order" : None,
            "IsAuctionRunning" : (header.get("IsAuctionRunning") if header else None),
            "InvoiceCode" : (header.get("InvoiceCode") if header else None),
            "BuyAllDiscountAmt": (header.get("BuyAllDiscountAmt") if header else None),
            "TotalDiscountAmount" : None,
            "TotalTaxAmount" : (header.get("TaxAmount") if header else None),
            "SubscriptionDiscount" : (header.get("SubscriptionDiscount") if header else None),
            "IsSubscriber" : (header.get("IsSubscriber") if header else None)
          }
        if cleaned["OrderStatus"] == "CANCELLED":
            cleaned["orderlevelCancelReason"] = (header.get("orderlevelCancelReason") if header else None)
            cleaned["orderlinelevelCancelReason"] = (header.get('orderlinelevelCancelReason') if header else None)
            cleaned["CancelDate"] = (header.get("CancelDate") if header else None)
       
        if cleaned["IsSubscriber"]:
            cleaned["SubscriberStatus"] = (header.get("SubscriberStatus") if header else None)
            cleaned["SubscriptionFrequency"] = (header.get("SubscriptionFrequency") if header else None)
            cleaned["SubscriptionDuration"] = (header.get("SubscriptionDuration") if header else None)

        total_discount_amount = 0
        shipping_charges = 0
        items = []
        for item in data_rows:
            item_status = item.get("ItemStatus")
            message = ""
            try:
                if item.get("NarvarStatus") == "Delivered":
                    item_status = "Delivered"
                    cleaned["OrderStatus"] = "Delivered"
                elif item.get("NarvarStatus") == "In transit":
                    message = "Currently this item is shipped and cannot be cancelled. if customer asked for cancellation, suggest them to place return/ replcement request once after getting delivery."
                elif cleaned.get("OrderStatus", "") in ["INVOICED","PARTIAL_INVOICE","In warehouse yet to be shipped"]:
                    item_status = "In warehouse yet to be shipped"
                else:
                    if item.get("OrderStatus") == "CANCELLED":  
                        item_status = "Cancelled"

                total_discount_amount += float(item.get("Discount") or 0)
                shipping_charges += float(item.get("ShippingCharges") or 0)

                cleaned["TotalDiscountAmount"] = total_discount_amount
                cleaned["TotalShippingcharges_forthis_order"] = shipping_charges
                raw_delivery_date = item.get("ExpectedDeliveryDate")
                items.append({
                    "ItemCode": item.get("ItemCode",None),
                    "ItemName": item.get("ItemName",None),
                    "ItemStatus": item_status,
                    "message": message,
                    "TrackingNumber": item.get("TrackingNumber",None),
                    "NarvarStatus" : item.get("NarvarStatus",None),
                    "DeliveryDate": safe_parse_delivery_date(raw_delivery_date),
                    "carrier" : get_carrier(item.get("TrackingURL",None)),
                    "ItemQuantity": item.get("ItemQuantity",None),
                    "ItemCancelDate" : item.get("ItemCancelDate",None)
                })
            
            except (ValueError, TypeError) as e:
                 logger.exception(f"Value error occurred while processing item: {e}")
    else:  # refunds

        cleaned = {
            "SalesorderCode": order.get("SalesorderCode",None),
            "OrderDate": (header.get("OrderDate") if header else None) or order.get("OrderDate",None),
            "ItemDescription":  (header.get("ItemDescription") if header else None) or order.get("ItemDescription",None)
        }
        items = []
        for item in order_info.get("Data", []):
            items.append({
                "SalesOrderCode": item.get("SalesOrderCode",None),
                "PaymentMode": item.get("PaymentMode",None),
                "RefundStatus": item.get("RefundStatus",None),
                "OrderSource" : item.get("OrderSource",None),
                "RefundInitiatedDate": item.get("RefundInitiatedDate",None),
                "RefundCreditedDate": item.get("RefundCreditedDate",None),
                "GrossTotalAmount" : item.get("GrossTotalAmount",None),
                "RefundedAmount": item.get("RefundedAmount",None),
                "ReturnShipping": item.get("ReturnShipping",None),
                "PendingRefund": item.get("PendingRefund",None),
                "ReturnStatus": item.get("ReturnStatus",None),
                "OrderBalanceAmount" : item.get("OrderBalanceAmount",None),
                "DeductionAmount" : item.get("DeductionAmount",None),
                "InvoiceCode": item.get("InvoiceCode",None)
            })
    
    cleaned["items"] = items
    return cleaned

async def fetch_with_retry(session: aiohttp.ClientSession, url: str, headers: dict) -> dict:
    """Fetch URL with automatic token retry on 401"""
    async with session.get(url, headers=headers) as resp:
        text = await resp.text()
        
        if resp.status in (400, 401) or "Unauthorized" in text:
            logger.warning("Token expired, refreshing...")
            token = await get_access_token()
            headers["Authorization"] = f"Bearer {token}"
            
            async with session.get(url, headers=headers) as retry_resp:
                if retry_resp.status == 200:
                    return await retry_resp.json()
                
                error_text = await retry_resp.text()
                raise Exception(f"Retry failed {retry_resp.status}: {error_text}")
        
        elif resp.status == 200:
            return await resp.json()
        
        raise Exception(f"Fetch failed {resp.status}: {text}")

async def fetch_detailed_orders(session_id,session, headers, full_orders , latest_orders, apply_filter: bool = False):

    async def fetch_order_details(order):

        orderno = order.get("SalesOrderCode")
        if not orderno:
            return None
        
        url_details = f"{settings.order_details_url}?orderno={orderno}"
        try:
            order_info = await fetch_with_retry(session, url_details, headers)
            return clean_order_data(order, order_info, "orders")
        except Exception as e:
            logger.error(f"[{session_id}] Failed fetching details for {orderno}: {e}")
            return {
                "SalesOrderCode": orderno,
                "OrderStatus": order.get("OrderStatus"),
                "OrderDate": order.get("OrderDate"),
                "TotalGrossAmount": order.get("TotalGrossAmount"),
                "items": []
            }

    tasks = []
    for order in latest_orders:
        if not order.get("items"):   
            tasks.append(fetch_order_details(order))

    results = await asyncio.gather(*tasks, return_exceptions=False)

    enriched_orders = [r for r in results if r]
    enriched_map = {o["SalesOrderCode"]: o for o in enriched_orders}
   
    final_full_orders = []
    final_latest_orders = []
    # for o in full_orders:
    #     enriched = enriched_map.get(o.get("SalesOrderCode"))
    #     final_full_orders.append(enriched if enriched else dict(o))

    if apply_filter:
       
        for o in latest_orders:
            enriched = enriched_map.get(o.get("SalesOrderCode"))
            if enriched:
                final_latest_orders.append(enriched)
            else:
                o_copy = dict(o)
                if "items" not in o_copy:
                    o_copy["items"] = []
                final_latest_orders.append(o_copy)
    logger.info(
        f"[{session_id}] Enriched {len(enriched_orders)} orders "
        f"out of {len(latest_orders)} needing details"
    )

    return final_full_orders , final_latest_orders

async def fetch_detailed_refunds(session_id, session, headers, full_refunds, latest_refunds, apply_filter: bool = False ) :

    if not isinstance(full_refunds, list) or not isinstance(latest_refunds, list):
        raise ValueError("full_refunds and latest_refunds must be lists")

    async def fetch_refund_details(refund):

        orderno = refund.get("SalesorderCode")
        if not orderno:
            logger.error(f"[{session_id}] Refund missing SalesorderCode: {refund}")
            return None
        
        url_details = f"{settings.order_refund_details_url}?orderno={orderno}"
        try:
            refund_info = await fetch_with_retry(session, url_details, headers)
            return clean_order_data(refund, refund_info, "refunds")
        except Exception as e:
            logger.error(f"[{session_id}] Failed fetching refund details for {orderno}: {e}")
            refund_copy = dict(refund)
            refund_copy["items"] = []
            return refund_copy
    
    tasks = [
        fetch_refund_details(refund)
        for refund in latest_refunds
        if not refund.get("items")  
    ]

    results = await asyncio.gather(*tasks, return_exceptions=False)
    enriched_refunds = [r for r in results if r]
    enriched_map = {r["SalesorderCode"]: r for r in enriched_refunds if "SalesorderCode" in r}

    final_full_refunds = []
    final_latest_refunds = []
    # for o in full_refunds:
    #     sid = o.get("SalesorderCode")
    #     enriched = enriched_map.get(sid)
    #     if enriched:
    #         final_full_refunds.append(enriched)
    #     else:
    #         fallback = dict(o)
    #         if "items" not in fallback:
    #             fallback["items"] = []
    #         final_full_refunds.append(fallback)

    if apply_filter:

        for refund in latest_refunds:

            sid = refund.get("SalesorderCode")
            enriched = enriched_map.get(sid)

            if enriched:
                final_latest_refunds.append(enriched)
            else:
                fallback = dict(refund)
                if "items" not in fallback:
                    fallback["items"] = []
                final_latest_refunds.append(fallback)

    logger.info(
        f"[{session_id}] Enriched {len(enriched_refunds)} refunds "
        f"out of {len(latest_refunds)} missing details"
    )

    return final_full_refunds , final_latest_refunds

async def fetch_customer_orders_with_details(
    phone_number: str,
    session_id: str,
    order_id: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    exact_date : Optional[str] = None,
    date_range : Optional[bool] = None,
    full_order_id : Optional[str] = None,
    item_code: Optional[str] = None,
    product_name :Optional[str] = None,
) -> Any:
    """
    Fetch customer orders with session-aware caching
    """
    
    phone = phone_number.replace("+1", "", 1).strip()
    cache_manager = get_cache_manager()
    
    logger.info(f"[{session_id}] Fetching orders for {phone}")
    
    async def apply_filters(orders: List[dict]) -> Any:
        """Filter orders based on order_id, start_date, end_date"""

        if not orders:
            return {"message": "No orders found"}

        for o in orders:
            if "items" not in o or not isinstance(o["items"], list):
                o["items"] = []

        filtered = orders
        
        def parse_order_date(date_str: str):

            date_str = date_str.replace("-", "/")

            formats = [
                "%Y/%m/%dT%H:%M:%S.%f",  # 2025/11/11T09:47:17.78
                "%Y/%m/%dT%H:%M:%S",     # 2025/11/11T09:47:17
                "%m/%d/%Y %H:%M:%S",     # 11/11/2025 09:47:17
                "%Y/%m/%d",              # 2025/11/11
            ]

            for fmt in formats:
                try:
                    return datetime.strptime(date_str, fmt).date()
                except ValueError:
                    continue

            raise ValueError(f"Unsupported order date format: {date_str}")

        def parse_user_date(date_str: str):

            for sep in ["-", "."]:
                date_str = date_str.replace(sep, "/")

            formats = (
                "%d/%m/%Y",  # 23/11/2023
                "%m/%d/%Y",  # 11/23/2023
                "%Y/%m/%d",  # 2023/11/23
                # "%Y/%d/%m",  # 2023/23/11
            )

            parsed = None

            for fmt in formats:
                try:
                    return datetime.strptime(date_str, fmt).date()
                except ValueError:
                    pass

            parts = date_str.split("/")

            if len(parts) != 3:
                raise ValueError(f"Unsupported date format: {date_str}")

            d1, d2, d3 = map(int, parts)

            candidates = [
                (d1, d2, d3),  # DD/MM/YYYY
                (d2, d1, d3),  # MM/DD/YYYY
                (d3, d2, d1),  # YYYY/MM/DD
            ]

            for day, month, year in candidates:

                if not (1 <= month <= 12 and year >= 1 and day >= 1):
                    continue

                max_day = monthrange(year, month)[1]

                day = min(day, max_day)

                return date(year, month, day)

            raise ValueError(f"Unsupported date format: {date_str}")
        
        def parse_exact_date(date_str: str):

            if not date_str or not isinstance(date_str, str):
                raise ValueError("No valid date string provided")

            # Normalize separators to `/`
            for sep in ["-", "."]:
                date_str = date_str.replace(sep, "/")

            # Supported formats
            formats = [
                "%d/%m/%Y",  # 23/11/2025
                "%m/%d/%Y",  # 11/23/2025
            ]

            parsed = None

            for fmt in formats:
                try:
                    parsed_dt = datetime.strptime(date_str, fmt)
                    parsed = parsed_dt
                    break
                except ValueError:
                    continue

            if parsed is None:
                raise ValueError(f"Unsupported date format: {date_str}")

            # # Replace year with the current year
            # current_year = datetime.today().year
            # parsed = parsed.replace(year=current_year)

            return parsed.date()

        if order_id:
            order_id_trim = order_id.strip()
            filtered = [
                o for o in filtered
                if o.get("SalesOrderCode") == order_id_trim
                or o.get("SalesOrderCode", "").endswith(order_id_trim[-5:])
            ]
            logger.info(f"[%s] Order details for given order code : {order_id_trim}",session_id)
            if not filtered:
                return {
                    "message" : """ No order are found on this given order code, Recheck the order code with customer  also ASK custmor, if they are referring to order that is two months ago , if so , ask for only the full order code of the order. """
                } 

        if full_order_id:
            detail = await fetch_single_order_detail( session_id, order_id = full_order_id)
            if detail:
                return {
                    "message" : "While presenting these order details to the customer , make it crisp and conversational and strictly donot use any markdown..",
                    "data" : f"{detail}"
                }
            logger.info(f"[%s] No order details for given order code : {full_order_id}",session_id)
            return {"message": "No order found with given full order code as well, ask customer to recheck the order code."}

        if exact_date:
            
            parsed_exact_date = parse_exact_date(exact_date)
            filtered = [
                o for o in filtered
                if parse_order_date(o["OrderDate"])  == parsed_exact_date
            ]
            if not  filtered:
                return { "message": "No orders found on the Exact given date. may be you can try asking the user to get date range with 2-3 days." }
            
        if start_date or end_date:
            fmt = "%Y-%m-%d"
            today = today_local()
            prev  = today_local() - timedelta(days=10)
           
            try:
                if date_range:
                    
                    start_dt = parse_user_date(start_date) if start_date else parse_user_date(today)
                    end_dt = parse_user_date(end_date) if end_date else parse_user_date(prev)
                else:
                    center = parse_user_date(start_date)
                    start_dt = center - timedelta(days=3)
                    end_dt = center + timedelta(days=3)
            except Exception as e:
                return {"message": f"Invalid date: {e}"}

            def within(o):
                od = parse_order_date(o["OrderDate"])
                if start_dt and od < start_dt: return False
                if end_dt and od > end_dt: return False
                return True

            filtered = [o for o in filtered if within(o)]

            # def date_filter(filter_list : List, start_date, end_date):

            #     if start_date:
            #         start_dt = parse_user_date(start_date)
            #         filter_list = [
            #             o for o in filter_list
            #             if parse_order_date(o["OrderDate"]) >= start_dt
            #         ]

            #     if end_date:
            #         end_dt = parse_user_date(end_date)
            #         filter_list = [
            #             o for o in filter_list
            #             if parse_order_date(o["OrderDate"]) <= end_dt
            #         ]
            #     return filter_list
            
            # if date_range:
            #     filtered = date_filter(filtered, start_date, end_date)    
            # else:
            #     previous_date = parse_user_date(start_date) - timedelta(days = 3)
            #     future_date   = parse_user_date(start_date) + timedelta(days = 3)
            #     filtered = date_filter(filtered, previous_date, future_date)  

            if not filtered:
                return {"message": "No orders found for given date range, suggest customer that should we check on couple of dates previous or after to the given data or any other range, this could help to find the details looking for, based on customer response take the action."}

        if product_name:
            keywords = product_name.lower().split()
            updated_filtered = []

            for order in filtered:
                items = order.get("items", [])

                if not isinstance(items, list):
                    continue

                # Check if ANY keyword matches ANY item
                name_match = any(
                    any(
                        word in item.get("ItemName", "").lower()
                        for word in keywords
                    )
                    for item in items
                )

                if name_match:
                    updated_filtered.append(order)
                
            if updated_filtered:
                   filtered = updated_filtered
                
        if item_code:
            filtered = [
                    o
                    for o in filtered
                    if any(
                        item.get("ItemCode") == item_code
                        for item in (o.get("items") or [])
                    ) ]
            if not filtered:
                return {
                    "message" : """ No orders are found on this given  item code, Recheck the  item code with customer also ASK , if there are referring to order that is two months ago , if so , suggest them to provide the full_order_code, instead of itemcode.  """
                } 

        if len(filtered) > 6:
            key = "filtered_orders"
            await cache_manager.set(session_id, key, filtered)
            return {
                    "message": (
                        f"Based on the available data, the customer has a total of {len(filtered)} orders. "
                        f"The following are the top 6 orders retrieved from the current data. "
                        "Explain these orders to the customer. If the customer requires additional order details "
                        "beyond this set, retrieve more records by querying smaller date ranges sequentially "
                        "and provide the corresponding information."
                    ),
                    "data": filtered[0:6]
                }

        

        orders_missing_details = [ o for o in filtered if not o.get("items") ]

        if orders_missing_details:
            details = []
            for o in orders_missing_details:
                detail = await fetch_single_order_detail( session_id, order_dict = o )
                if detail:
                    details.append(detail)
            details_map = {d["SalesOrderCode"]: d for d in details if d}

            for i, o in enumerate(orders):
                code = o.get("SalesOrderCode")
                if code in details_map:
                    orders[i] = details_map[code]

            await cache_manager.set(session_id, "orderdetails", orders)
            filtered = [details_map.get(o.get("SalesOrderCode"), o) for o in filtered]

        return {
            "message" : "While presenting the order details to the customer, make sure that you provide in way like product name and the orderdate with clear and correct information and provide the exact details after asking the exact order they are looking for, make it crisp and conversational and strictly donot use any markdown..",
            "data" : filtered
        }
        
                
    
    cached_message = await cache_manager.get(session_id, "order_message")
    if cached_message:
        return {
            "message" : cached_message
        }

    cached_orders = await cache_manager.get(session_id, "orderdetails")
    if cached_orders:
        logger.info(f"[{session_id}] Returning cached orders")      
        return await apply_filters(cached_orders)
    
    inflight_result = await cache_manager.wait_for_inflight(session_id, "orderdetails")
    if inflight_result:
        logger.info(f"[{session_id}] Returning inflight result")
        return await apply_filters(inflight_result)
    
    async def fetch_and_cache():
       
        headers = {
            "accept": "*/*",
            "Authorization": f"Bearer {os.getenv('bearer_token', settings.bearer_token or '')}",
            "Content-Type": "application/json-patch+json",
        }
        BATCH_SIZE = 12
        
        async with aiohttp.ClientSession() as session:
            # Fetch all orders
            url_orders = f"{settings.customer_order_url}?phoneno={phone}"
            orders_response = await fetch_with_retry(session, url_orders, headers)

            if orders_response.get("ReturnCode") == 1:
                if orders_response.get("Message")  == "There are no undelivered orders":
                    response = {
                        "message": (
                            "There are no undelivered orders on this phone number. I will now connect you to a ShopLC support agent. would that be okay?"
                        ),
                        "action": (
                            "After fully delivering the message to the customer, based on the customer response:"
                            "call the `connect_to_another_customer_service_representative` tool. "
                            "This is a rapid-action tool and will not let you continue speaking to Customer and creates the dissatisfaction, invoking it before the message completes "
                            "may disconnect the call prematurely."
                        )
                    }
                    logger.warning(f"{session_id} : {orders_response} : {phone}")
                    await cache_manager.set(session_id, "order_message", response)
                    return []

            if orders_response.get("ReturnCode") == -2:
                response = {
                    "message" : """ Suggest this to the customer : 
                            Apologies! it looks like this phone number is associated to multiple profiles, 
                            to have this resolved I will connect you to a Shoplc support agent, would that be okay?     
                        """,
                   "action": (
                            "After fully delivering the message to the customer, based on the customer response"
                            "call the `connect_to_another_customer_service_representative` tool. "
                            "This is a rapid-action tool and will not let you continue speaking to Customer and creates the dissatisfaction, invoking it before the message completes "
                            "may disconnect the call prematurely."
                        )
                } 
                logger.warning(f"{session_id} : {orders_response} : {phone}")
                await cache_manager.set(session_id, "order_message", response)
                return []
            
            if orders_response.get("ReturnCode") == -4:
                 
                message =   """ No orders are present, Ask customer if they referring to 2 months older refunds , then ask for full order code   """
                logger.warning(f"{session_id} : {orders_response} : {phone}")
                await cache_manager.set(session_id, "order_message", message)
                return []

            if not orders_response or "Data" not in orders_response:
                logger.warning(f"[{session_id}] No orders found for {phone}")
                return []
            
            all_orders = orders_response.get("Data", [])
            
            # latest_orders = sorted(all_orders, key=lambda x: x["OrderDate"], reverse=True)
            latest_orders = sorted(
                all_orders,
                key=lambda x: x.get("OrderDate", ""),
                reverse=True
            )

            cached_orders = await cache_manager.get(session_id, "orderdetails") or []

            for i in range(0, len(latest_orders), BATCH_SIZE):
                batch = latest_orders[i : i + BATCH_SIZE]  

                _ , detailed_orders = await fetch_detailed_orders(
                    session_id,
                    session,
                    headers,
                    latest_orders,
                    batch,
                    apply_filter=True
                )

                # Merge instead of append (flat list)
                cached_orders.extend(detailed_orders)
                await cache_manager.set(session_id, "orderdetails", cached_orders)
                # final_orders, _ = await fetch_detailed_orders(session_id,session, headers, all_orders, latest_orders, apply_filter = False)

    task = asyncio.create_task(fetch_and_cache())
    cache_manager.track_inflight(session_id, "orderdetails", task)

    try:
        final_orders = await task
    finally:
        cache_manager.remove_inflight(session_id, "orderdetails")

async def fetch_customer_refund_orders_with_details(
    phone_number: str,
    session_id: str,
    order_id: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    exact_date : Optional[str] = None,
    date_range : Optional[bool] = None,
    full_order_id : Optional[str] = None,
    product_name :Optional[str] = None
) -> Any:
    """
    Fetch customer refund orders with session-aware caching
    Similar structure to fetch_customer_orders_with_details
    """
   
    phone = phone_number.replace("+1", "", 1).strip()
    cache_manager = get_cache_manager()
    
    logger.info(f"[{session_id}] Fetching refunds for {phone}")
    
    async def apply_filters(orders: List[dict]) -> Any:
        """Filter refund orders"""

        if not orders:
            return {"message": "No orders found"}

        for o in orders:
            if "items" not in o or not isinstance(o["items"], list):
                o["items"] = []

        filtered = orders
        
        def parse_order_date(date_str: str):

            date_str = date_str.replace("-", "/")

            formats = [
                "%Y/%m/%dT%H:%M:%S.%f",  # 2025/11/11T09:47:17.78
                "%Y/%m/%dT%H:%M:%S",     # 2025/11/11T09:47:17
                "%m/%d/%Y %H:%M:%S",     # 11/11/2025 09:47:17
                "%Y/%m/%d",              # 2025/11/11
            ]

            for fmt in formats:
                try:
                    return datetime.strptime(date_str, fmt).date()
                except ValueError:
                    continue

            raise ValueError(f"Unsupported order date format: {date_str}")

        def parse_user_date(date_str: str):

            for sep in ["-", "."]:
                date_str = date_str.replace(sep, "/")

            formats = (
                "%d/%m/%Y",  # 23/11/2023
                "%m/%d/%Y",  # 11/23/2023
                "%Y/%m/%d",  # 2023/11/23
                # "%Y/%d/%m",  # 2023/23/11
            )

            parsed = None

            for fmt in formats:
                try:
                    return datetime.strptime(date_str, fmt).date()
                except ValueError:
                    pass

            parts = date_str.split("/")

            if len(parts) != 3:
                raise ValueError(f"Unsupported date format: {date_str}")

            d1, d2, d3 = map(int, parts)

            candidates = [
                (d1, d2, d3),  # DD/MM/YYYY
                (d2, d1, d3),  # MM/DD/YYYY
                (d3, d2, d1),  # YYYY/MM/DD
            ]

            for day, month, year in candidates:

                if not (1 <= month <= 12 and year >= 1 and day >= 1):
                    continue

                max_day = monthrange(year, month)[1]

                day = min(day, max_day)

                return date(year, month, day)

            raise ValueError(f"Unsupported date format: {date_str}")
        
        def parse_exact_date(date_str: str):

            if not date_str or not isinstance(date_str, str):
                raise ValueError("No valid date string provided")

            # Normalize separators to `/`
            for sep in ["-", "."]:
                date_str = date_str.replace(sep, "/")

            # Supported formats
            formats = [
                "%d/%m/%Y",  # 23/11/2025
                "%m/%d/%Y",  # 11/23/2025
            ]

            parsed = None

            for fmt in formats:
                try:
                    parsed_dt = datetime.strptime(date_str, fmt)
                    parsed = parsed_dt
                    break
                except ValueError:
                    continue

            if parsed is None:
                raise ValueError(f"Unsupported date format: {date_str}")

            # Replace year with the current year
            # current_year = datetime.today().year
            # parsed = parsed.replace(year=current_year)

            return parsed.date()

        if order_id:
            order_id_trim = order_id.strip()
            filtered = [
                o for o in filtered
                if o.get("SalesorderCode") == order_id_trim
                or o.get("SalesorderCode", "").endswith(order_id_trim[-5:])
            ]
            logger.info(f"[%s] found refund details for given refund order code :{order_id_trim}",session_id)
            
            if not filtered:
                return {
                    "message" : """ No refund order is found with the given order code,
                                    ASK custmor if there are referring to refund that is two months ago , 
                                    if so , ask for only the full refund order code, else recheck the order code with customer """
                }
            
 
        if full_order_id:
            detail = await fetch_single_refund_detail( session_id = session_id, order_id = full_order_id)
            if detail:
                return {
                    "message" : "While presenting these refund order details to the csutomer , make it crisp and conversational and strictly donot use any markdown..",
                    "data" : f"{detail}"
                }
            logger.info(f"[%s] No refund details for given refund order code : {full_order_id}",session_id)
            return f"No refund order found with given full Order Code as well, ask customer to recheck the order code"

        if exact_date:
            parsed_exact_date = parse_exact_date(exact_date)
            filtered = [
                o for o in filtered
                if parse_order_date(o["OrderDate"]) == parsed_exact_date
            ]
            logger.info(f"[%s] Found refund details for given date : {parse_exact_date}")
            if not filtered:
                logger.info(f"[%s] Not Found refund details for given date : {parse_exact_date}")
                return "No refund orders found on the Exact given date. may be you can try asking the user to get date range with 2-3 days or for another exact date."

        if product_name:
        
            keywords = product_name.lower().split()

            filtered = [
                order
                for order in filtered
                if any(
                    word in order.get("ItemDescription", "").lower()
                    for word in keywords
                )]

        if start_date or end_date:
            fmt = "%Y-%m-%d"
            today = today_local()
            prev  = today_local() - timedelta(days=20)
            try:
                if date_range:
                    start_dt = parse_user_date(start_date) if start_date else today
                    end_dt = parse_user_date(end_date) if end_date else prev
                else:
                    center = parse_user_date(start_date)
                    start_dt = center - timedelta(days=3)
                    end_dt = center + timedelta(days=3)
            except Exception as e:
                return {"message": f"Invalid date: {e}"}

            def within(o):
                od = parse_order_date(o["OrderDate"])
                if start_dt and od < start_dt: return False
                if end_dt and od > end_dt: return False
                return True

            filtered = [o for o in filtered if within(o)]
            # def date_filter(filter_list : List, start_date, end_date):
            #     if start_date:
            #         start_dt = parse_user_date(start_date)
            #         filter_list = [
            #             o for o in filter_list
            #             if parse_order_date(o["OrderDate"]) >= start_dt
            #         ]

            #     if end_date:
            #         end_dt = parse_user_date(end_date)
            #         filter_list = [
            #             o for o in filter_list
            #             if parse_order_date(o["OrderDate"]) <= end_dt
            #         ]
            #     return filter_list
            
            # if date_range:
            #     filtered = date_filter(filtered, start_date, end_date)    
            # else:
            #     previous_date = parse_user_date(start_date) - timedelta(days = 3)
            #     future_date   = parse_user_date(start_date) + timedelta(days = 3)
            #     filtered = date_filter(filtered, previous_date, future_date)  
  
        if len(filtered) > 8:
            key = "filtered_refunds"
            await cache_manager.set(session_id, key, filtered)
            return {
                "message": f"The user has {len(filtered)} refund orders within the selected date range. Present these refund details to the customer. If the customer needs more refund information, fetch additional records by querying smaller date ranges sequentially and share the results accordingly.",
                "data" : filtered[0:8]
            } 
 
        orders_missing_details = [ o for o in filtered if not o.get("items") ]

        if orders_missing_details:
            details = []
            for o in orders_missing_details:
                detail = await fetch_single_refund_detail(
                        order_dict = {
                            "order_code": o["SalesorderCode"],
                            "OrderDate": o["OrderDate"],
                            "ItemDescription": o["ItemDescription"],
                        } , session_id = session_id)
                order_detail = await fetch_single_order_detail(session_id, order_id = o["SalesorderCode"])
                if detail:
                    if order_detail:
                        detail["order_detail"] = order_detail
                    details.append(detail)

            details_map = {d["SalesorderCode"]: d for d in details if d}

            for i, o in enumerate(orders):
                code = o.get("SalesorderCode")
                if code in details_map:
                    orders[i] = details_map[code]

            await cache_manager.set(session_id, "refunddetails", orders) 
            filtered = [details_map.get(o.get("SalesorderCode"), o) for o in filtered]
        
        return {
            "message" : "While presenting these order details to the customer , make it crisp and conversational and strictly donot use any markdown..",
            "data" : filtered
        }
        
    
    cached_message = await cache_manager.get(session_id, "refund_message")
    if cached_message:
        return {
            "message" : cached_message
        }

    cached_refunds = await cache_manager.get(session_id, "refunddetails")
    if cached_refunds:
        logger.info(f"[{session_id}] Returning cached refunds")
        return await apply_filters(cached_refunds)
    
    inflight_result = await cache_manager.wait_for_inflight(session_id, "refunddetails")
    if inflight_result:
        logger.info(f"[{session_id}] Waiting for inflight refunddetails task")
        return await apply_filters(inflight_result)
    

    async def fetch_and_cache():
        headers = {
            "accept": "*/*",
            "Authorization": f"Bearer {os.getenv('bearer_token', settings.bearer_token or '')}",
            "Content-Type": "application/json-patch+json",
        }
        
        async with aiohttp.ClientSession() as session:
            url_refunds = f"{settings.refund_details_url}?phoneno={phone}"
            refunds_response = await fetch_with_retry(session, url_refunds, headers)
            
            if refunds_response.get("ReturnCode") == 1:
                if refunds_response.get("Message")  == "There are no undelivered orders":
                    response = {
                        "message": (
                            "There are no undelivered orders on this mobile number. I will now connect you to a ShopLC support agent , would that be okay?"
                        ),
                        "action": (
                            "After fully delivering the message to the customer, "
                            "call the `connect_to_another_customer_service_representative` tool. "
                            "This is a rapid-action tool and will not let you continue speaking to Customer and creates the dissatisfaction, invoking it before the message completes "
                            "may disconnect the call prematurely."
                        )
                    }
                    logger.warning(f"{session_id} : {refunds_response} : {phone}")
                    await cache_manager.set(session_id, "order_message", response)
                    return []

            if refunds_response.get("ReturnCode") == -2:
                response = {
                    "message" : """ Strictly, Suggest this to the customer : 
                            Apologies it looks like this phone number is associated to multiple profiles, 
                            to have this resolved I will connect you to a Shoplc support Agent, would that be okay?    
                        """,
                    "action": (
                            "After fully delivering the message to the customer, based on the customer response:"
                            "call the `connect_to_another_customer_service_representative` tool. "
                            "This is a rapid-action tool and will not let you continue speaking to Customer and creates the dissatisfaction, invoking it before the message completes "
                            "may disconnect the call prematurely."
                        )
                    }
                logger.warning(f"{session_id} : {refunds_response} : {phone}")
                await cache_manager.set(session_id, "refund_message", response)
                return []

            if refunds_response.get("ReturnCode") == -4:
                 
                message =   """ No refunds are present , Ask customer if they referring to 2 months older refunds , then ask for full order code   """
                logger.warning(f"{session_id} : {refunds_response} : {phone}")
                await cache_manager.set(session_id, "refund_message", message)
                return []


            if not refunds_response or "Data" not in refunds_response:
                logger.warning(f"[{session_id}] No refunds found for {phone}")
                return []
            
            all_refunds = refunds_response.get("Data", [])
            
            if not all_refunds:
                return []
            
            # Fetch details for latest 30% of refunds
            enrich_count = max(1, round(len(all_refunds) * 0.3))

            latest_refunds = sorted(all_refunds, key=lambda x: x["OrderDate"], reverse=True)

            cached_refunds = await cache_manager.get(session_id, "refunddetails") or []

            BATCH_SIZE = 20

            for i in range(0, len(latest_refunds), BATCH_SIZE):
                batch = latest_refunds[i : i + BATCH_SIZE]  

                _ , detailed_refunds = await fetch_detailed_refunds(
                    session_id,
                    session,
                    headers,
                    latest_refunds,
                    batch,
                    apply_filter=True
                )

                cached_refunds.extend(detailed_refunds)
                await cache_manager.set(session_id, "refunddetails", cached_refunds)
            
            # final_refunds, _ = await fetch_detailed_refunds(session_id,session, headers, all_refunds, latest_refunds, apply_filter = False)
 
            # await cache_manager.set(session_id, "refunddetails", final_refunds)
                
    task = asyncio.create_task(fetch_and_cache())
    cache_manager.track_inflight(session_id, "refunddetails", task)
    
    try:
        final_refunds = await task
    finally:
        cache_manager.remove_inflight(session_id, "refunddetails")

def get_today_date():
	today = today_local()
	day = today.day
	month = today.strftime("%B")
	year = today.year
	return f"Current month is {month}, today's date is {day}, and the current year is {year}, Also next year is {year+1}, previous year is {year-1}. Use this info and approximate the dates by user statements.(sometimes, if year end comes, user might be referring to months like january, for next year and if year start comes, user might be referring to months like december, for previous year.)"

async def get_particular_order_info(
    phone_number: str,
    session_id: str,
    product_name  : Optional[str] = None,
    min_limit : Optional[str] = None,
    max_limit : Optional[str] = None,
    order_id : Optional[str]  = None
    ):

    cache_manager = get_cache_manager()
    data_dir = settings.data_dir
    filename = f"{data_dir}/cache/{session_id}.json"

    headers = {
        "accept": "*/*",
        "Authorization": f"Bearer {os.getenv('bearer_token', settings.bearer_token or '')}",
        "Content-Type": "application/json-patch+json",
    }

    def load_json(filtered : bool = None):
        if os.path.exists(filename):
            with open(filename, "r") as f:
                data  = json.load(f)
                if filtered:
                    if "filtered_orders" in data:
                       return data["filtered_orders"]["value"]
                    else:
                        return []
                else:
                    return data["orderdetails"]["value"]

    filtered_orders = load_json(filtered = True)
    full_orders = load_json()

    if order_id and not filtered_orders:
        order_details =  await fetch_single_order_detail( session_id, order_id = order_id)
        return order_details

    if isinstance(filtered_orders,list) and not filtered_orders:
        logger.debug(f"[{session_id}] no filtered orders in the cache json.")
        return "There are no filtered orders , so probably you will have to use another tool according to user query or if the query is about the order details of an order then first call the 'fetch_customer_orders_with_details' to set/ narrow the list and use the current method. so clearly understand the user query and use the tools."

    async with aiohttp.ClientSession() as session:

        _ , final_filtered_orders = await fetch_detailed_orders(session_id, session, headers, full_orders, filtered_orders, apply_filter = True)

    await cache_manager.set(session_id, "filtered_orders", final_filtered_orders)
    
    results = []

    filtered_for_order_id = final_filtered_orders  

    for order in final_filtered_orders:

        if product_name:
            keywords = product_name.lower().split()
            items = order.get("items", [])
            if isinstance(items, list):
                name_match = any(
                    any(word in item.get("ItemName", "").lower() for word in keywords)
                    for item in items
                )
                if name_match:
                    results.append(order)


        amount = order["TotalGrossAmount"]

        if amount is not None and amount != "":
            try:
                amount = float(amount)
            except ValueError:
                amount = 0.0

        amount_match = False
        if min_limit is not None and amount >= float(min_limit):
            amount_match = True

        if max_limit is not None and amount <= float(max_limit):
            amount_match = True

        if amount_match:
            results.append(order)
    
    if order_id:
        order_id_trim = order_id.strip()
        filtered_for_order_id = [
            o for o in final_filtered_orders
            if o.get("SalesOrderCode") == order_id_trim
            or o.get("SalesOrderCode", "").endswith(order_id_trim[-5:])
        ]

        if not filtered_for_order_id:
            return {
                "message": "No orders found with given Order code, try out with other details like name or amount range"
            }

        # merge with previous matches
        results.extend(filtered_for_order_id)
    
    final = {o["SalesOrderCode"]: o for o in results}.values()

    if final:
        return { 
            "content" :  "While presenting these orders to customers , make it crisp and conversational and strictly donot use any markdown..",
             "results" : final
         }
    return { "message" : "No orders found with the given details like names or the order amount range. Try out maybe by asking for prodcut names and amount separetly." }

async def get_particular_refund_info(
    phone_number: str,
    session_id: str,
    product_name  : Optional[List[str]] = None,
    min_limit : Optional[str] = None,
    max_limit : Optional[str] = None,
    order_id : Optional[str]  = None
    ):
    cache_manager = get_cache_manager()

    data_dir = settings.data_dir
    filename = f"{data_dir}/cache/{session_id}.json"



    headers = {
        "accept": "*/*",
        "Authorization": f"Bearer {os.getenv('bearer_token', settings.bearer_token or '')}",
        "Content-Type": "application/json-patch+json",
    }

    def load_json(filtered : bool = None):
        if os.path.exists(filename):
            with open(filename, "r") as f:
                data  = json.load(f)
                if filtered:
                    if "filtered_refunds" in data:
                        return data["filtered_refunds"]["value"]
                    else:
                        return []
                else:
                    return data["refunddetails"]["value"]

    filtered_refunds = load_json(filtered = True)
    full_refunds = load_json()

    if isinstance(filtered_refunds,list) and not filtered_refunds:
        logger.debug(f"[{session_id}] no filtered orders in the cache json.")
        return "There are no filtered refunds , so probably you will have to use another tool according to user query or if the query is about the refund details of an order then first call the 'fetch_customer_refund_orders_with_details' to set/ narrow the list and use the current tool to search for more exact details."
        
    async with aiohttp.ClientSession() as session:

        _ , final_filtered_refunds = await fetch_detailed_refunds(session_id, session, headers, full_refunds, filtered_refunds, apply_filter = True)

    await cache_manager.set(session_id, "filtered_refunds", final_filtered_refunds)

    results = []
    
    filtered_for_order_id = final_filtered_refunds 

    for order in final_filtered_refunds :

        matched = False

        if product_name:
            keywords = product_name.lower().split()
            name = order["ItemDescription"].lower()
            if any(word in name for word in keywords):
                results.append(order)  
                matched = True
        
        items = order.get("items", [])

        # default amount
        amount = 0.0

        if isinstance(items, list) and len(items) > 0:
            raw_amount = items[0].get("RefundedAmount")

            if raw_amount is not None and raw_amount != "":
                try:
                    amount = float(raw_amount)
                except ValueError:
                    amount = 0.0

        if min_limit is not None:
            if amount >= float(min_limit):
                matched = True

        if max_limit is not None:
            if amount <= float(max_limit):
                matched = True

        if matched:
            results.append(order)
    
    if order_id:

        order_id_trim = order_id.strip()

        filtered_for_order_id = [
            o for o in final_filtered_refunds
            if o.get("SalesorderCode") == order_id_trim
            or o.get("SalesorderCode", "").endswith(order_id_trim[-5:])
        ]

        if not filtered_for_order_id:
            return {
                "message": (
                    "No refund orders found with the given Order Code. "
                    "Try other details like product name or refund amount range."
                )
            }

        results.extend(filtered_for_order_id)
    
    final_results = {o["SalesorderCode"]: o for o in results}.values()

    if final_results:
        return { 
            "content" : "While presenting the orders, make it cris and conversational with user, And Strictly Donot use any Markdown while answering.",
             "results" :  list(final_results)
         }
    return {
        "message" : "No refunds are found with given details like names or the refund amount range. Try out maybe by giving prodcut names and amount separately."
    }
        
async def fetch_single_order_detail( session_id: str, order_id: Optional[str] = None, order_dict : Optional[dict] = None) -> Optional[dict]:
    """Fetch details for a single order"""
    
    cache_manager = get_cache_manager()
    headers = {
        "accept": "*/*",
        "Authorization": f"Bearer {os.getenv('bearer_token', settings.bearer_token or '')}",
        "Content-Type": "application/json-patch+json",
    }
    # if not order_id:
    #     return None
    order_dict_verify = False

    if order_dict is None:
        order_dict = {}
    else:
        order_dict_verify = True
        order_id = order_dict.get("SalesOrderCode")

    if order_id and len(order_id) < 6 and len(order_id) > 0:
        cached_orders = await cache_manager.get(session_id, "orderdetails")
        if cached_orders and isinstance(cached_orders, list):
            for order in cached_orders:
                full_code = order.get("SalesOrderCode", "")
                if full_code.endswith(order_id[-5:]):
                    order_id = full_code
                    break
                # if order.get("SalesOrderCode", "").endswith(order_id[-5:]) == order_id:
                #     order_id = order.get("SalesOrderCode")
        else:
            logger.warning(f"[{session_id}] No cached orders available")
            return None

    async with aiohttp.ClientSession() as session:
        
        url = f"{settings.order_details_url}?orderno={order_id}"
        try:
            order_info = await fetch_with_retry(session, url, headers)
            order_base = ( order_dict if order_dict_verify else {"SalesOrderCode": order_id} )
            logger.info(f"[%s] Fetched details for the order code : {order_id}", session_id)
            return clean_order_data(order_base, order_info, "orders")
        except Exception as e:
            logger.error(f"[{session_id}] Failed fetching details for {order_id}: {e}")
            return None

async def fetch_single_refund_detail( session_id: str, order_id : Optional[str] = None, order_dict : Optional[dict] = None,) -> Optional[dict]:
    """Fetch details for a single refund order"""
    
    headers = {
        "accept": "*/*",
        "Authorization": f"Bearer {os.getenv('bearer_token', settings.bearer_token or '')}",
        "Content-Type": "application/json-patch+json",
    }
    if order_dict is None:
        order_dict = { }
    if order_dict and "order_code" in order_dict:
        order_id = order_dict["order_code"]
    
    async with aiohttp.ClientSession() as session:
        url = f"{settings.order_refund_details_url}?orderno={order_id}"
        try:
            refund_info = await fetch_with_retry(session, url, headers)
            order_dict["SalesorderCode"] = order_id
            refund_base =  order_dict
            logger.info(f"[%s] Fetched details for the refund order code : {order_id}", session_id)
            return clean_order_data(refund_base, refund_info, "refunds")
        except Exception as e:
            logger.error(f"[{session_id}] Failed fetching refund details for {order_id}: {e}")
            return None

@tool
async def fetch_account_level_budget_pay( ):
    """
    Fetch account-level budget pay information for a customer.
    Returns available limit, total limit, used limit, and installment details.
    """
    # print("------------tool called")
    return "user has 1000 dollars of budget pay pending amount"

    # phone = phone_number.replace("+1", "", 1).strip()
    # cache_manager = get_cache_manager()

    # async def apply_filters(budget_data : List):

        # filtered_data = copy.deepcopy(budget_data)
        
        # def safe_float(val):
        #     try:
        #         return float(val)
        #     except (TypeError, ValueError):
        #         return 0.0

        # def parse_order_date(date_str: str):

        #     date_str = date_str.replace("-", "/")

        #     formats = (
        #         "%Y/%m/%dT%H:%M:%S.%f",
        #         "%Y/%m/%dT%H:%M:%S",
        #         "%Y/%m/%d",
        #     )
        #     # formats = [
        #     #     "%Y/%m/%dT%H:%M:%S.%f",  # 2025/11/11T09:47:17.78
        #     #     "%Y/%m/%dT%H:%M:%S",     # 2025/11/11T09:47:17
        #     #     "%m/%d/%Y %H:%M:%S",     # 11/11/2025 09:47:17
        #     #     "%Y/%m/%d",              # 2025/11/11
        #     # ]

        #     for fmt in formats:
        #         try:
        #             return datetime.strptime(date_str, fmt).date()
        #         except ValueError:
        #             continue

        #     raise ValueError(f"Unsupported order date format: {date_str}")
        
        # def parse_user_date(date_str: str):

        #     for sep in ["-", "."]:
        #         date_str = date_str.replace(sep, "/")

        #     formats = (
        #         "%d/%m/%Y",  # 23/11/2023
        #         "%m/%d/%Y",  # 11/23/2023
        #         "%Y/%m/%d",  # 2023/11/23
        #         # "%Y/%d/%m",  # 2023/23/11
        #     )

        #     parsed = None

        #     for fmt in formats:
        #         try:
        #             return datetime.strptime(date_str, fmt).date()
        #         except ValueError:
        #             pass

        #     parts = date_str.split("/")

        #     if len(parts) != 3:
        #         raise ValueError(f"Unsupported date format: {date_str}")

        #     d1, d2, d3 = map(int, parts)

        #     candidates = [
        #         (d1, d2, d3),  # DD/MM/YYYY
        #         (d2, d1, d3),  # MM/DD/YYYY
        #         (d3, d2, d1),  # YYYY/MM/DD
        #     ]

        #     for day, month, year in candidates:

        #         if not (1 <= month <= 12 and year >= 1 and day >= 1):
        #             continue

        #         max_day = monthrange(year, month)[1]

        #         day = min(day, max_day)

        #         return date(year, month, day)

        #     raise ValueError(f"Unsupported date format: {date_str}")
        #     # if parsed is None:
        #     #     raise ValueError(f"Unsupported user date format: {date_str}")

        #     # # Replace year with current year
        #     # current_year = datetime.today().year
        #     # parsed = parsed.replace(year=current_year)

        # if start_date or end_date:

        #     start_dt = None
        #     end_dt = None
        #     fmt = "%Y-%m-%d"
        #     today = today_local()
        #     prev  = today_local() + timedelta(days=30)

        #     try:
        #         start_dt = parse_user_date(start_date) if start_date else today
        #         end_dt = parse_user_date(end_date) if end_date else prev
    
        #     except Exception as e:
        #         return {"message": f"Invalid date: {e}"}

        #     def within(o):
        #         od = parse_order_date(
        #             o.get("PendingInstallmentDate") or o.get("NextInstallmentDate")
        #         )
        #         if not od:
        #             return False
        #         if start_dt and od < start_dt:
        #             return False
        #         if end_dt and od > end_dt:
        #             return False
        #         return True

        #     data = filtered_data[0]

        #     filtered_pending = [
        #         inst for inst in data.get("PendingInstallments", [])
        #         if within(inst)
        #     ]

        #     total_pending_amount = sum(
        #         safe_float(inst.get("PendingInstallmentAmount"))
        #         for inst in filtered_pending
        #     )
        #     data["PendingInstallments"] = filtered_pending
        #     data["TotalAmountDueInDateRange"] = round(total_pending_amount, 2)
       
        #     data.pop("NextInstallment", None)

        #     bpstatus = str(data.get("CustomerBpStatus", "")).lower()

        #     if bpstatus != "goodstanding":
        #         data["message"] = "Customer status is not good standing, there might be a Overdue amount yet to be paid, then only they will be able to use the budget pay further."
        #     else:
        #         data["message"] = "Customers should be able to use the Budget pay, as they are in good standing status as there is overdue."
        #     # print(f"----------------------{data["PendingInstallments"]}")
        #     if not data["PendingInstallments"]:
        #         return {
        #             "message" : " There are no payments that customer owe with in the given date range.",
        #             "data" : filtered_data
        #         }
            
       
        # return {
        #     "message" : "While presenting the budget information to customers, make it crisp and conversational ands strictly donot use any markdown..",
        #     "data" : filtered_data
        # }

    

    # cached_message = await cache_manager.get(session_id, "bp_message")
    # if cached_message:
    #     return {
    #         "message" : cached_message
    #     }

    # inflight_result = await cache_manager.wait_for_inflight(session_id, "budgetpay")
    # if inflight_result:
    #     logger.info(f"[{session_id}] Returning inflight result")
    #     return await apply_filters(inflight_result)
    
    # cached_budget = await cache_manager.get(session_id, "budgetpay")
    # if cached_budget:
    #     logger.info(f"[{session_id}] Returning cached budget details")
    #     return await apply_filters(cached_budget) 

    # async def fetch_and_cache():
        
        # headers = {
        #     "accept": "*/*",
        #     "Authorization": f"Bearer {os.getenv('bearer_token', settings.bearer_token or '')}",
        #     "Content-Type": "application/json-patch+json",
        # }

        # async with aiohttp.ClientSession() as session:

            # url = f"{settings.account_level_budget_pay_details_url}?phoneno={phone}&months=3"
            # # bpstatus_url = f"{settings.bp_status_url}?homephoneno={phone}"

            # try:
            #     budget_data = await fetch_with_retry(session, url, headers)
            #     # bpstatus_data = await fetch_with_retry(session, bpstatus_url, headers)

            #     # if not bpstatus_data or "Data" not in budget_data:
            #     #     logger.warning(f"[{session_id}] No budget pay data found for phone {phone}")

            #     if not budget_data or "Data" not in budget_data:
            #         logger.warning(f"[{session_id}] No budget pay data found for phone {phone}")
            #         bp_message =  "No budget pay data found for this account"
            #         await cache_manager.set(session_id, "bp_message", bp_message)
            #         return ""
                
            
            #     if budget_data.get("ReturnCode") == -2:
            #         response = {
            #             "message" : """ Strictly, suggest this to the customer : 
            #                     Apologies it looks like this phone number is associated to multiple profiles, 
            #                     to have this resolved I will connect you to a Shoplc support Agent, would that be okay?   
            #                 """,
            #              "action": (
            #                 "After fully delivering the message to the customer,  based on customer response:"
            #                 "call the `connect_to_another_customer_service_representative` tool. "
            #                 "This is a rapid-action tool and will not let you continue speaking to Customer and creates the dissatisfaction, invoking it before the message completes "
            #                 "may disconnect the call prematurely."
            #             )
            #         }        
            #         logger.warning(f"[{session_id}] No budget pay data found for phone {phone} : {budget_data}")
            #         await cache_manager.set(session_id, "bp_message", response)            
            #         return ""

            #     if len(budget_data["Data"]) <= 0:
            #         logger.warning(f"[{session_id}] No payments for this  {phone}")
            #         bp_message =  "No budget payments left top be paid, so they have zero due and pending amount"
            #         await cache_manager.set(session_id, "bp_message", bp_message)
            #         return ""
            #     # budget_data["CustomerBpStatus"] = bpstatus_data.get("CustomerBpStatus")
            #     logger.info(f"[{session_id}] Successfully fetched budget pay data for {phone}")
            #     await cache_manager.set(session_id,"budgetpay", budget_data["Data"])

            # except Exception as e:
            #     logger.error(f" [{session_id}] : Failed fetching budget pay: {e}")
            #     bp_message = f"Failed fetching budget pay: {e}"
            #     await cache_manager.set(session_id, "bp_message", bp_message)
    
    # task = asyncio.create_task(fetch_and_cache())
    # cache_manager.track_inflight(session_id, "budgetpay", task)
    # try:            
    #     final_bp = await task
    # except Exception as e:
    #     logger.error(f"[{session_id}] Error occured while fetching the details.{e}")
    #     # return f"Error occured while fetching budget pay details {e}"
    # finally:
    #     cache_manager.remove_inflight(session_id, "budgetpay")


@tool
async def fetch_budget_pay_balance(phone_number: str, session_id: str, order_id : str = None, exact_date : str = None, full_order_id : str = None):
    """
    Fetch budget pay balance for a specific order.
    Returns the remaining amount due (DueAmount) for the Budget Pay plan.
    """
    # phone_number = 
    phone = phone_number.replace("+1", "", 1).strip()
    cache_manager = get_cache_manager()

    async def apply_filters( orders : List[Dict]  , exact_date : str = None, order_id : str = None) :
        
        if not orders:
            logger.warning("apply_filters received an empty orders list")
            return "No order data"

        filtered = orders
        
        def parse_order_date(date_str: str):

            date_str = date_str.replace("-", "/")

            formats = [
                "%Y/%m/%dT%H:%M:%S.%f",  # 2025/11/11T09:47:17.78
                "%Y/%m/%dT%H:%M:%S",     # 2025/11/11T09:47:17
                "%m/%d/%Y %H:%M:%S",     # 11/11/2025 09:47:17
                "%Y/%m/%d",              # 2025/11/11
            ]

            for fmt in formats:
                try:
                    return datetime.strptime(date_str, fmt).date()
                except ValueError:
                    continue

            raise ValueError(f"Unsupported order date format: {date_str}")

        # def parse_user_date(date_str: str):

            # for sep in ["-", "."]:
            #     date_str = date_str.replace(sep, "/")

            # formats = [
            #     "%d/%m/%Y",  # 23/11/2023
            #     "%m/%d/%Y",  # 11/23/2023
            #     "%Y/%m/%d",  # 2023/11/23
            #     "%Y/%d/%m",  # 2023/23/11
            # ]

            # parsed = None

            # for fmt in formats:
            #     try:
            #         parsed = datetime.strptime(date_str, fmt)
            #         break
            #     except ValueError:
            #         continue

            # if parsed is None:
            #     raise ValueError(f"Unsupported user date format: {date_str}")

            # # Replace year with current year
            # # current_year = datetime.today().year
            # # parsed = parsed.replace(year=current_year)

            # return parsed.date()
        
        def parse_user_date(date_str: str):

            for sep in ["-", "."]:
                date_str = date_str.replace(sep, "/")

            formats = (
                "%d/%m/%Y",  # 23/11/2023
                "%m/%d/%Y",  # 11/23/2023
                "%Y/%m/%d",  # 2023/11/23
                "%Y/%d/%m",  # 2023/23/11
            )

            parsed = None

            for fmt in formats:
                try:
                    return datetime.strptime(date_str, fmt).date()
                except ValueError:
                    pass

            parts = date_str.split("/")

            if len(parts) != 3:
                raise ValueError(f"Unsupported date format: {date_str}")

            d1, d2, d3 = map(int, parts)

            candidates = [
                (d1, d2, d3),  # DD/MM/YYYY
                (d2, d1, d3),  # MM/DD/YYYY
                (d3, d2, d1),  # YYYY/MM/DD
            ]

            for day, month, year in candidates:

                if not (1 <= month <= 12 and year >= 1 and day >= 1):
                    continue

                max_day = monthrange(year, month)[1]

                day = min(day, max_day)

                return date(year, month, day)

            raise ValueError(f"Unsupported date format: {date_str}")

        def parse_exact_date(date_str: str):

            if not date_str or not isinstance(date_str, str):
                raise ValueError("No valid date string provided")

            # Normalize separators to `/`
            for sep in ["-", "."]:
                date_str = date_str.replace(sep, "/")

            # Supported formats
            formats = [
                "%d/%m/%Y",  # 23/11/2025
                "%m/%d/%Y",  # 11/23/2025
            ]

            parsed = None

            for fmt in formats:
                try:
                    parsed_dt = datetime.strptime(date_str, fmt)
                    parsed = parsed_dt
                    break
                except ValueError:
                    continue

            if parsed is None:
                raise ValueError(f"Unsupported date format: {date_str}")

            # Replace year with the current year
            # current_year = datetime.today().year
            # parsed = parsed.replace(year=current_year)

            return parsed.date()

        if order_id:
            order_id_trim = order_id.strip()
            filtered = [
                o for o in filtered
                if o.get("SalesOrderCode") == order_id_trim
                or o.get("SalesOrderCode", "").endswith(order_id_trim[-5:])
            ] 
            if filtered:
                logger.info(f"{session_id} found the budgetpay order {filtered[0]} for phone {phone}")
            if not filtered:
                logger.info("No orders present with the given order code")
                return "There are no budget pay orders with the given order code , if you have the fullordercode from the orderdetails Use it via full_order_id field and try again."
        
        if exact_date:
            parsed_exact_date = parse_exact_date(exact_date)
            filtered = [
                o for o in filtered
                if parse_order_date(o["OrderDate"])  == parsed_exact_date
            ]
            if filtered:
                return filtered

        if not filtered:
            logger.info(f"[{session_id}] no orders present for this mobile number {phone}")
            return "No orders found with given details, so probably it may not be present under Budget pay. As it could  belong to full payment orders."

        return filtered

    async def fetch_and_cache():

        headers = {
            "accept": "*/*",
            "Authorization": f"Bearer {os.getenv('bearer_token', settings.bearer_token or '')}",
            "Content-Type": "application/json-patch+json",
        }

        async with aiohttp.ClientSession() as session:
            
            order_level_url = f"{settings.order_level_budget_url}?phoneno={phone}"
            
            if full_order_id and full_order_id is not None:
                return await fetch_balance(session, full_order_id, headers, session_id)

            cached_orders = await cache_manager.get(session_id, "order_level_bp")

            if cached_orders:
                try:
                    logger.info(f"[{session_id}] Using cached budget pay orders")
                    filtered_orders = await apply_filters(cached_orders, exact_date, order_id)
                    return await fetch_balance(session, filtered_orders[0]["SalesOrderCode"], headers, session_id)
                except:
                    logger.warning(f"[{session_id}] Error occured while fetching the details of budget pay")
                    return "Error occured while fetching the details of budget pay"

            logger.info(f"[{session_id}] Fetching fresh budget pay order list")
            order_level_data = await fetch_with_retry(session, order_level_url, headers)

            if order_level_data.get("ReturnCode") == -2:
                response = {
                    "message" : """ Strictly, Suggest this to the customer : 
                            Apologies it looks like this phone number is associated to multiple profiles, 
                            to have this resolved I will connect you to a Shoplc support agent, would that be okay?.    
                        """,
                     "action": (
                        "After fully delivering the message to the customer, based on the customer response :"
                        "call the `connect_to_another_customer_service_representative` tool. "
                        "This is a rapid-action tool and will not let you continue speaking to Customer and creates the dissatisfaction, invoking it before the message completes "
                        "may disconnect the call prematurely."
                    )
                     }
                logger.warning(f"{session_id} : {order_level_data} : {phone}")
                return response
            
            if order_level_data.get("ReturnCode") == -4:
                logger.warning(f"{session_id} : {order_level_data} : {phone}")
                return {
                    "message" :  """ No budgetpay orders are present with dates 
                                    ASK custmor if there are referring to budgetpay order that is probably a couple months ago , 
                                    if so , ask for only the full budgetpay order code, else recheck the order code with customer """
                }

            if not order_level_data or "Data" not in order_level_data:
                logger.warning(f"[{session_id}] No budget pay data found for phone {phone}")
                return "No budget pay data found"

            logger.info(f"[{session_id}] Successfully fetched order level budget pay data for {phone}")
                
            orders = order_level_data["Data"]
            
            if not orders:
                logger.warning(f"[{session_id}] No order data  {order_level_data} : returned for {phone}")
                return "No order data"  

            await cache_manager.set(session_id,"order_level_bp", orders)

            filtered_orders = await apply_filters(orders, exact_date, order_id)
            
            if isinstance(filtered_orders, str):
                logger.warning(f"[{session_id}] apply_filters returned message: {filtered_orders}")
                return filtered_orders

            return await fetch_balance(session, filtered_orders[0]["SalesOrderCode"], headers, session_id)

    async def fetch_balance(session, order_no, headers, session_id):

        try:

            bp_url = f"{settings.budget_pay_balance_url}?orderno={order_no}"
            budget_data = await fetch_with_retry(session, bp_url, headers)

            if not budget_data or "Data" not in budget_data:
                logger.warning(f"{session_id} : {budget_data} ")
                return f"No budget pay data found for order {order_no}, confirm the order code with customer again, else suggest for either providing the date."

            logger.info(f"[{session_id}] BP fetched for order {order_no}")
            return {
                "message" :  "While presenting the budget information to customers , make it crisp and conversational and strictly donot use any markdown..",
                "data" : budget_data["Data"]
            }
           

        except Exception as e:
            logger.error(f" [{session_id}] : Failed fetching budget pay: {e}")
            return e
                
    # return await fetch_and_cache()
    return "user has 1000 dollars of budget pay pending amount"
