import io
import zipfile
import requests
import pandas as pd
from bs4 import BeautifulSoup
from datetime import datetime
import pytz

def get_active_spot_price():
    # 1. Base URL for AEMO's 5-minute predispatch/forecast files (P5MIN)
    base_url = "http://nemweb.com.au"
    
    # 2. Scrape directory index to find the newest zip file
    response = requests.get(base_url)
    if response.status_code != 200:
        raise Exception("Failed to connect to AEMO P5MIN feed.")
        
    soup = BeautifulSoup(response.text, 'html.parser')
    links = [a['href'] for a in soup.find_all('a', href=True) if a['href'].endswith('.zip')]
    if not links:
        raise Exception("No active market price files found.")
        
    # Grab the absolute latest file in the list
    latest_file_url = "http://nemweb.com.au" + links[-1]
    
    # 3. Download and open the zip file directly in memory
    file_response = requests.get(latest_file_url)
    zip_file = zipfile.ZipFile(io.BytesIO(file_response.content))
    csv_filename = zip_file.namelist()[0]
    
    # 4. Extract interleaved CSV lines matching the P5MIN REGIONPRICE rows
    valid_rows = []
    headers = None
    
    with zip_file.open(csv_filename) as f:
        for line in io.TextIOWrapper(f, 'utf-8'):
            parts = line.strip().split(',')
            
            # Identify the column headers layout for prices
            if parts[0] == 'I' and 'REGIONALPRICES' in parts:
                headers = parts[4:]  # Slice out AEMO's standard file headers
                
            # Grab the forecast price data rows
            elif parts[0] == 'D' and 'REGIONALPRICES' in parts:
                valid_rows.append(parts[4:])
                
    if not valid_rows or not headers:
        return pd.DataFrame()
        
    # 5. Build raw dataframe
    df = pd.DataFrame(valid_rows, columns=headers)
    
    # Convert technical columns to correct data types
    df['RRP'] = pd.to_numeric(df['RRP'])
    df['INTERVAL_DATETIME'] = pd.to_datetime(df['INTERVAL_DATETIME'])
    
    # 6. FILTER STRATEGY: Grab ONLY the first interval for each region
    # The first interval in the file is the current active 5-minute spot block.
    df = df.sort_values(by='INTERVAL_DATETIME')
    current_spot_prices = df.groupby('REGIONID').first().reset_index()
    
    return current_spot_prices[['INTERVAL_DATETIME', 'REGIONID', 'RRP']]

# Run the real-time active spot engine
try:
    active_market = get_active_spot_price()
    
    # Get current local system time vs market time (AEST)
    market_clock = datetime.now(pytz.utc).astimezone(pytz.timezone('Australia/Brisbane')).strftime('%Y-%m-%d %H:%M:%S')
    
    print(f"\n⚡ CURRENT ACTIVE SPOT MARKET PRICES (As of Market Clock: {market_clock} AEST) ⚡")
    print("=========================================================================")
    print(active_market.to_string(index=False))
    print("=========================================================================")
    print("*Note: These values indicate the current running trading interval price, before final settlement.*")

except Exception as e:
    print(f"❌ Market feed extraction failed: {e}")
