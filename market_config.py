"""Tickers for indices, sectors, global markets and macro proxies (all on Yahoo)."""

BROAD_INDICES = {
    "Nifty 50": "^NSEI",
    "Sensex": "^BSESN",
    "Nifty 500": "^CRSLDX",
    "Nifty Midcap 150": "NIFTYMIDCAP150.NS",
    "Nifty Smallcap 250": "NIFTYSMLCAP250.NS",
    "Nifty Bank": "^NSEBANK",
}

SECTOR_INDICES = {
    "Bank": "^NSEBANK",
    "Financial Services": "NIFTY_FIN_SERVICE.NS",
    "PSU Bank": "^CNXPSUBANK",
    "IT": "^CNXIT",
    "Auto": "^CNXAUTO",
    "Pharma": "^CNXPHARMA",
    "Healthcare": "NIFTY_HEALTHCARE.NS",
    "FMCG": "^CNXFMCG",
    "Metal": "^CNXMETAL",
    "Energy": "^CNXENERGY",
    "Oil & Gas": "NIFTY_OIL_AND_GAS.NS",
    "Realty": "^CNXREALTY",
    "Infra": "^CNXINFRA",
    "Media": "^CNXMEDIA",
    "Consumer Durables": "NIFTY_CONSR_DURBL.NS",
    "PSE": "^CNXPSE",
    "Commodities": "^CNXCMDT",
}

GLOBAL_MARKETS = {
    "S&P 500": "^GSPC",
    "Nasdaq": "^IXIC",
    "Hang Seng": "^HSI",
    "Nikkei 225": "^N225",
}

MACRO_MARKET = {
    "India VIX": "^INDIAVIX",
    "USD/INR": "INR=X",
    "Dollar Index": "DX-Y.NYB",
    "US 10Y Yield": "^TNX",
    "Brent Crude": "BZ=F",
    "Gold (USD/oz)": "GC=F",
    "Silver (USD/oz)": "SI=F",
    "Copper (USD/lb)": "HG=F",
    "Platinum (USD/oz)": "PL=F",
    "Palladium (USD/oz)": "PA=F",
}


def all_market_tickers() -> dict[str, str]:
    out: dict[str, str] = {}
    for group in (BROAD_INDICES, SECTOR_INDICES, GLOBAL_MARKETS, MACRO_MARKET):
        out.update(group)
    return out


# FRED series (no API key needed via the CSV endpoint).
FRED_SERIES = {
    "INDIRLTLT01STM": "India 10Y G-sec yield (%)",
    "IRSTCI01INM156N": "India call money rate (%) — proxy for RBI policy stance",
    "DGS10": "US 10Y Treasury yield (%)",
    "INDLOLITOAASTSAM": "OECD leading indicator — India (100 = trend)",
    "FEDFUNDS": "US Fed funds rate (%)",
}

# NSE index names in /api/allIndices used for valuation tracking.
VALUATION_INDICES = ["NIFTY 50", "NIFTY 500", "NIFTY MIDCAP 150", "NIFTY SMALLCAP 250", "NIFTY BANK", "NIFTY IT"]
