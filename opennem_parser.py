import requests
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

OPENELECTRICITY_TOKEN = "oe_16VjxavFWhJp1a3dP5jaoF"

_format_dt = lambda dt: dt.astimezone(ZoneInfo("Australia/Sydney")).replace(tzinfo=None).isoformat()

def fetch_price(token: str, start: datetime, end: datetime) -> float:
    
    params = {"metrics": ["price"], "network_region": "VIC1", "date_start": _format_dt(start), "date_end": _format_dt(end)}
    
    response = requests.get("https://api.openelectricity.org.au/v4/market/network/NEM", headers={"Authorization": f"Bearer {token}"}, params=params)
    response.raise_for_status()
    metric_data = next((item for item in response.json().get('data', []) if item.get('metric') == 'price'), {})
    results = metric_data.get('results', [])
    dispatch = next((r for r in results if r.get('id', '').endswith('.dispatch')), results[0] if results else {})
    
    for _, value in reversed(dispatch.get('data', [])):
        if value is not None:
            return value
    raise ValueError("Could not parse 'price' from API response.")

if __name__ == "__main__":
    try:
        end_date = datetime.now(timezone.utc)
        price = fetch_price(OPENELECTRICITY_TOKEN, end_date - timedelta(days=1), end_date)
        print(f"Price: {price}")
    except (requests.exceptions.RequestException, ValueError) as e:
        print(f"An error occurred: {e}")
