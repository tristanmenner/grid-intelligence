import requests
import json
import pandas as pd

# --- CONFIGURATION (UPDATE THESE!) ---
HOST = "http://10.176.130.2"

# 1. Copy from Browser Dev Tools -> Network -> Request Headers -> Cookie
JSESSIONID = "JSESSIONID=57e9ebdc0c978052bbf891c7d37c3e57969fbfcf9409b4ebf5.node0" 

# 2. Copy from Browser Dev Tools -> Network -> Request Headers -> x-niagara-csrfToken
# (Crucial for POST requests!)
CSRF_TOKEN = "1DPlr6YFU4H%2FQIpcewdXJodpnB6dyybY" 

# The Point Path we found in the HAR file
# We use the double-BQL syntax: Point -> History -> Select Data
BQL_QUERY = "station:|slot:/Drivers/ModbusAsyncNetworkPM2/Bw_Batt_1_Incoming_MSB/points/Bw_Batt_1_MSB/Total_App_Power|bql:history:bql:select timestamp, value order by timestamp desc limit 1000"

# --- THE SCRIPT ---
def fetch_battery_data():
    print(f"🚀 Attempting to hijack session...")
    
    # 1. Setup Headers (Mimicking the Browser)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Content-Type": "application/json",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
        "x-niagara-csrfToken": CSRF_TOKEN,  # <--- The secret key
        "Origin": HOST,
        "Referer": f"{HOST}/ord/station:%7Cslot:/Graphics/Deakin_Home/Burwood_Campus/Battri_Hub/charts/trends%7Cview:GFX"
    }

    # 2. Setup Cookies
    cookies = {
        "JSESSIONID": JSESSIONID,
        "niagara_userid": "DUTristanM" # Optional but good to have
    }

    # 3. The Payload
    payload = {
        "query": BQL_QUERY
    }

    # 4. Fire the Request
    # Note the semicolon in 'search;' - this is specific to N4 box servlet
    url = f"{HOST}/box/search;" 
    
    try:
        print(f"📡 Sending POST to {url}...")
        response = requests.post(url, json=payload, headers=headers, cookies=cookies, timeout=10)
        
        # 5. Debugging Response
        if response.status_code != 200:
            print(f"❌ Failed with Status: {response.status_code}")
            print(f"Response: {response.text[:500]}")
            return

        # 6. Parse JSON
        try:
            data = response.json()
        except json.JSONDecodeError:
            print("❌ Error: Server returned 200 OK but content was not JSON.")
            print("Snippet:", response.text[:200])
            return

        # 7. Process Data
        if 'results' in data:
            print(f"✅ Success! Retrieved {len(data['results'])} records.")
            
            clean_rows = []
            for row in data['results']:
                # Extract timestamp and value safely
                if 'timestamp' in row and 'value' in row:
                    clean_rows.append({
                        "Timestamp": row['timestamp'],
                        "Value_kW": row['value']
                    })
            
            # Save to CSV
            if clean_rows:
                df = pd.DataFrame(clean_rows)
                filename = "battery_power_data.csv"
                df.to_csv(filename, index=False)
                print(f"💾 Saved to {filename}")
                print("\n--- DATA PREVIEW ---")
                print(df.head())
            else:
                print("⚠️ Results array was empty.")
        else:
            print("⚠️ JSON received but no 'results' key found.")
            print(json.dumps(data, indent=2)[:500])

    except Exception as e:
        print(f"❌ Critical Error: {e}")

# Run it
if __name__ == "__main__":
    fetch_battery_data()