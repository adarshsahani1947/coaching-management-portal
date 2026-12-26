"""
Coaching Management Portal — Global & Cascading India/Bihar Address Helper (`core/geo_helper.py`)
Supports:
  - Worldwide Countries list (defaults to India -> Bihar -> Begusarai -> Teghra, editable)
  - Dynamic State -> District filtering across India
  - Bihar District -> Subdivision cascade
  - Rural vs. Urban address classification:
      * Rural: Country -> State -> District -> Subdivision -> Block -> Gram Panchayat -> Village (+ Tola/Locality, Ward, PO, PS, PIN, Landmark)
      * Urban: Country -> State -> District -> Subdivision -> Urban Local Body (ULB) -> Ward (+ Mohalla/Locality, Street/Road, House No, PO, PS, PIN, Landmark)
  - Official Teghra Subdivision blocks (Teghra, Bachhwara, Bhagwanpur, Mansoorchak)
  - Preserves 100% backward compatibility with existing flat address fields:
    address_line, post_office, police_station, city_block, subdivision, district, state, country, postal_code
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

COUNTRIES: List[str] = [
    "India", "United States", "United Kingdom", "Canada", "Australia",
    "United Arab Emirates", "Singapore", "Germany", "France", "Nepal",
    "Bangladesh", "Sri Lanka", "Bhutan", "Saudi Arabia", "Qatar",
    "Kuwait", "Oman", "Malaysia", "Japan", "South Korea",
    "New Zealand", "South Africa", "Nigeria", "Kenya", "Brazil", "Mexico", "Other",
]

INDIA_STATES_UTS: List[str] = [
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh",
    "Goa", "Gujarat", "Haryana", "Himachal Pradesh", "Jharkhand",
    "Karnataka", "Kerala", "Madhya Pradesh", "Maharashtra", "Manipur",
    "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Punjab",
    "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana", "Tripura",
    "Uttar Pradesh", "Uttarakhand", "West Bengal",
    "Andaman and Nicobar Islands", "Chandigarh", "Dadra and Nagar Haveli and Daman and Diu",
    "Delhi (NCT)", "Jammu and Kashmir", "Ladakh", "Lakshadweep", "Puducherry",
]

INDIA_STATE_DISTRICTS: Dict[str, List[str]] = {
    "Bihar": [
        "Araria", "Arwal", "Aurangabad", "Banka", "Begusarai", "Bhagalpur", "Bhojpur", "Buxar",
        "Darbhanga", "East Champaran", "Gaya", "Gopalganj", "Jamui", "Jehanabad", "Kaimur",
        "Katihar", "Khagaria", "Kishanganj", "Lakhisarai", "Madhepura", "Madhubani", "Munger",
        "Muzaffarpur", "Nalanda", "Nawada", "Patna", "Purnia", "Rohtas", "Saharsa", "Samastipur",
        "Saran", "Sheikhpura", "Sheohar", "Sitamarhi", "Siwan", "Supaul", "Vaishali", "West Champaran",
    ],
    "Uttar Pradesh": [
        "Agra", "Aligarh", "Ayodhya", "Azamgarh", "Bareilly", "Ghaziabad", "Gorakhpur",
        "Gautam Buddha Nagar", "Jhansi", "Kanpur Nagar", "Lucknow", "Mathura", "Meerut",
        "Mirzapur", "Moradabad", "Prayagraj", "Saharanpur", "Varanasi",
    ],
    "Jharkhand": [
        "Bokaro", "Chatra", "Deoghar", "Dhanbad", "Dumka", "East Singhbhum", "Garhwa",
        "Giridih", "Godda", "Gumla", "Hazaribagh", "Jamtara", "Koderma", "Palamu", "Ramgarh", "Ranchi",
    ],
    "West Bengal": [
        "Alipurduar", "Bankura", "Birbhum", "Cooch Behar", "Darjeeling", "Hooghly", "Howrah",
        "Jalpaiguri", "Kolkata", "Malda", "Murshidabad", "Nadia", "North 24 Parganas",
        "Paschim Bardhaman", "Purba Medinipur", "South 24 Parganas",
    ],
    "Delhi (NCT)": [
        "Central Delhi", "East Delhi", "New Delhi", "North Delhi", "North East Delhi",
        "North West Delhi", "Shahdara", "South Delhi", "South East Delhi", "South West Delhi", "West Delhi",
    ],
    "Maharashtra": [
        "Ahmednagar", "Amravati", "Aurangabad", "Kolhapur", "Mumbai City", "Mumbai Suburban",
        "Nagpur", "Nashik", "Pune", "Raigad", "Satara", "Solapur", "Thane",
    ],
    "Karnataka": [
        "Bagalkot", "Ballari", "Belagavi", "Bengaluru Rural", "Bengaluru Urban", "Dakshina Kannada",
        "Dharwad", "Kalaburagi", "Mandya", "Mysuru", "Shivamogga", "Tumakuru", "Udupi",
    ],
    "Tamil Nadu": [
        "Chennai", "Coimbatore", "Cuddalore", "Erode", "Kanchipuram", "Madurai",
        "Salem", "Thanjavur", "Tiruchirappalli", "Tirunelveli", "Vellore",
    ],
    "Gujarat": [
        "Ahmedabad", "Amreli", "Anand", "Bharuch", "Bhavnagar", "Gandhinagar", "Jamnagar",
        "Junagadh", "Kutch", "Mehsana", "Rajkot", "Surat", "Vadodara",
    ],
    "Rajasthan": ["Ajmer", "Alwar", "Bikaner", "Jaipur", "Jaisalmer", "Jodhpur", "Kota", "Sikar", "Udaipur"],
    "Madhya Pradesh": ["Bhopal", "Gwalior", "Indore", "Jabalpur", "Rewa", "Sagar", "Satna", "Ujjain"],
    "Haryana": ["Ambala", "Faridabad", "Gurugram", "Hisar", "Karnal", "Kurukshetra", "Panipat", "Rohtak", "Sonipat"],
    "Punjab": ["Amritsar", "Bathinda", "Jalandhar", "Ludhiana", "Mohali", "Patiala"],
    "Odisha": ["Balasore", "Bhadrak", "Cuttack", "Ganjam", "Khordha", "Puri", "Sambalpur", "Sundargarh"],
    "Assam": ["Cachar", "Dibrugarh", "Jorhat", "Kamrup Metropolitan", "Nagaon", "Sonitpur", "Tinsukia"],
    "Andhra Pradesh": ["Anantapur", "Chittoor", "Guntur", "Krishna", "Kurnool", "Nellore", "Visakhapatnam"],
    "Telangana": ["Adilabad", "Hyderabad", "Karimnagar", "Khammam", "Nizamabad", "Rangareddy", "Warangal"],
    "Kerala": ["Alappuzha", "Ernakulam", "Kannur", "Kollam", "Kottayam", "Kozhikode", "Malappuram", "Thiruvananthapuram", "Thrissur"],
    "Uttarakhand": ["Almora", "Dehradun", "Haridwar", "Nainital", "Pauri Garhwal", "Udham Singh Nagar"],
    "Chhattisgarh": ["Bilaspur", "Durg", "Korba", "Raigarh", "Raipur", "Rajnandgaon"],
    "Himachal Pradesh": ["Kangra", "Kullu", "Mandi", "Shimla", "Solan"],
    "Goa": ["North Goa", "South Goa"],
    "Chandigarh": ["Chandigarh"],
    "Jammu and Kashmir": ["Anantnag", "Baramulla", "Jammu", "Kathua", "Srinagar", "Udhampur"],
    "Ladakh": ["Kargil", "Leh"],
    "Puducherry": ["Karaikal", "Mahe", "Puducherry", "Yanam"],
}

BIHAR_DISTRICT_SUBDIVISIONS: Dict[str, List[str]] = {
    "Begusarai": ["Teghra", "Begusarai Sadar", "Ballia", "Bakhri", "Manjhaul"],
    "Patna": ["Patna Sadar", "Patna City", "Danapur", "Barh", "Masaurhi", "Paliganj"],
    "Samastipur": ["Samastipur Sadar", "Dalsinghsarai", "Rosera", "Patori"],
    "Khagaria": ["Khagaria Sadar", "Gogri"],
    "Lakhisarai": ["Lakhisarai Sadar"],
    "Munger": ["Munger Sadar", "Haveli Kharagpur", "Tarapur"],
    "Darbhanga": ["Darbhanga Sadar", "Benipur", "Biraul"],
    "Muzaffarpur": ["Muzaffarpur East", "Muzaffarpur West"],
    "Bhagalpur": ["Bhagalpur Sadar", "Kahalgaon", "Naugachhia"],
    "Gaya": ["Gaya Sadar", "Sherghati", "Tekari", "Neemchak Bathani"],
    "Nalanda": ["Biharsharif", "Hilsa", "Rajgir"],
    "Vaishali": ["Hajipur", "Mahua", "Mahnar"],
    "Saran": ["Chhapra Sadar", "Marhaura", "Sonepur"],
    "Purnia": ["Purnia Sadar", "Banmankhi", "Baisi", "Dhamdaha"],
    "Katihar": ["Katihar Sadar", "Barsoi", "Manihari"],
    "Madhubani": ["Madhubani Sadar", "Benipatti", "Jhanjharpur", "Jainagar", "Phulparas"],
}

# Detailed Rural Hierarchy: Subdivision -> Block -> Gram Panchayats -> Villages
BIHAR_BLOCK_PANCHAYATS: Dict[str, Dict[str, List[str]]] = {
    "Teghra": {
        "Pidhauli": ["Pidhauli", "Ratanpur"],
        "Gaura-1": ["Gaura", "Madhurapur"],
        "Gaura-2": ["Gaura", "Ninga"],
        "Chilhai": ["Chilhai", "Ramdiri"],
        "Aadharpur": ["Aadharpur"],
        "Baro": ["Baro"],
        "Dhankaul": ["Dhankaul"],
        "Pipra Dodraj": ["Pipra Dodraj"],
        "Raghunathpur Barari": ["Raghunathpur Barari"],
        "Barauni-1": ["Barauni", "Amarpur"],
        "Samsa": ["Samsa"],
    },
    "Bachhwara": {
        "Bachhwara": ["Bachhwara", "Rani"],
        "Arwa": ["Arwa"],
        "Bhimsenpur": ["Bhimsenpur"],
        "Chamtha-1": ["Chamtha"],
        "Chamtha-2": ["Chamtha"],
        "Godhna": ["Godhna"],
        "Rudauli": ["Rudauli"],
    },
    "Bhagwanpur": {
        "Bhagwanpur": ["Bhagwanpur"],
        "Chandaur": ["Chandaur"],
        "Cheria": ["Cheria"],
        "Kiratpur": ["Kiratpur"],
        "Mehdaul": ["Mehdaul"],
        "Mojahidpur": ["Mojahidpur"],
    },
    "Mansoorchak": {
        "Mansoorchak": ["Mansoorchak"],
        "Baharampura": ["Baharampura"],
        "Ganpataul": ["Ganpataul"],
        "Govindpur": ["Govindpur"],
        "Satha": ["Satha"],
    },
}

# Urban Local Bodies (ULB) strictly separated from Gram Panchayats
SUBDIVISION_ULBS: Dict[str, Dict[str, Any]] = {
    "Teghra": {
        "Teghra Nagar Parishad": {"wards": [f"Ward {i}" for i in range(1, 26)], "type": "Nagar Parishad"},
        "Barauni Nagar Parishad": {"wards": [f"Ward {i}" for i in range(1, 29)], "type": "Nagar Parishad"},
    },
    "Begusarai Sadar": {
        "Begusarai Municipal Corporation": {"wards": [f"Ward {i}" for i in range(1, 46)], "type": "Municipal Corporation"},
    },
    "Ballia": {
        "Ballia Nagar Parishad": {"wards": [f"Ward {i}" for i in range(1, 26)], "type": "Nagar Parishad"},
    },
    "Bakhri": {
        "Bakhri Nagar Parishad": {"wards": [f"Ward {i}" for i in range(1, 27)], "type": "Nagar Parishad"},
    },
}

# Detailed cascading options for Teghra Subdivision (Begusarai, Bihar)
SUBDIVISION_DETAILS: Dict[str, Dict[str, List[str]]] = {
    "Teghra": {
        "blocks": ["Teghra", "Bachhwara", "Bhagwanpur", "Mansoorchak"],
        "police_stations": [
            "Teghra", "Phulwaria", "Barauni", "Bachhwara", "Bhagwanpur",
            "Mansoorchak", "Chakiya", "Zero Mile", "FCI / Refinery", "Barauni Rail (GRP)",
        ],
        "post_offices": [
            "Teghra", "Barauni", "Phulwaria", "Bachhwara", "Bhagwanpur",
            "Mansoorchak", "Pidhauli", "Gaura", "Aadharpur", "Barauni Junction",
            "Tilrath", "Bihat", "Malhipur", "Chakiya", "Pipra Dewas",
            "Shokhara", "Rani", "Godhna", "Ninga", "Samsa", "Lakhanpur", "Palidih",
        ],
        "block_post_offices": {
            "Teghra": ["Teghra", "Pidhauli", "Gaura", "Aadharpur", "Barauni", "Barauni Junction", "Bihat", "Tilrath", "Malhipur", "Chakiya", "Pipra Dewas", "Shokhara", "Phulwaria", "Ninga"],
            "Bachhwara": ["Bachhwara", "Rani", "Godhna", "Chamtha", "Arwa", "Rudauli", "Bhimsenpur"],
            "Bhagwanpur": ["Bhagwanpur", "Lakhanpur", "Palidih", "Chandaur", "Kiratpur", "Mehdaul", "Mojahidpur"],
            "Mansoorchak": ["Mansoorchak", "Satha", "Govindpur", "Ganpataul", "Baharampura", "Samsa"],
        },
    },
    "Begusarai Sadar": {
        "blocks": ["Begusarai", "Matihani", "Birpur", "Barauni"],
        "police_stations": ["Town PS Begusarai", "Muffasil", "Lohiya Nagar", "Matihani", "Birpur", "Singhaul"],
        "post_offices": ["Begusarai H.O", "Refinery Township", "Matihani", "Birpur", "Lohiya Nagar"],
    },
    "Ballia": {
        "blocks": ["Ballia", "Dandari", "Sahebpur Kamal"],
        "police_stations": ["Ballia", "Dandari", "Sahebpur Kamal"],
        "post_offices": ["Lakhminia", "Ballia", "Sahebpur Kamal", "Dandari"],
    },
    "Bakhri": {
        "blocks": ["Bakhri", "Gadhpura", "Naokothi"],
        "police_stations": ["Bakhri", "Gadhpura", "Naokothi"],
        "post_offices": ["Bakhri Bazar", "Gadhpura", "Naokothi"],
    },
    "Manjhaul": {
        "blocks": ["Cheria Bariarpur", "Chhorahi", "Khudabandpur"],
        "police_stations": ["Cheria Bariarpur", "Chhorahi", "Khudabandpur", "Manjhaul OP"],
        "post_offices": ["Manjhaul", "Cheria Bariarpur", "Chhorahi", "Khudabandpur"],
    },
}

DEFAULT_GEO: Dict[str, str] = {
    "country": "India",
    "state": "Bihar",
    "district": "Begusarai",
    "subdivision": "Teghra",
}

STANDARD_ADDRESS_FIELDS = (
    "address_line",
    "post_office",
    "police_station",
    "city_block",
    "subdivision",
    "district",
    "state",
    "country",
    "postal_code",
)


_GEO_CASCADE_JSON_CACHE: str | None = None


def get_geo_cascade_json() -> str:
    """Serialize cascading India/Bihar/Begusarai/Teghra geography tables once (cached)."""
    global _GEO_CASCADE_JSON_CACHE
    if _GEO_CASCADE_JSON_CACHE is None:
        _GEO_CASCADE_JSON_CACHE = json.dumps({
            "defaults": DEFAULT_GEO,
            "state_districts": INDIA_STATE_DISTRICTS,
            "bihar_subdivisions": BIHAR_DISTRICT_SUBDIVISIONS,
            "subdivision_details": SUBDIVISION_DETAILS,
            "block_panchayats": BIHAR_BLOCK_PANCHAYATS,
            "subdivision_ulbs": SUBDIVISION_ULBS,
        })
    return _GEO_CASCADE_JSON_CACHE


def get_geo_cascade_dict() -> Dict[str, Any]:
    """Return structured dictionary for API endpoint `/api/geo/cascade`."""
    return {
        "defaults": DEFAULT_GEO,
        "countries": COUNTRIES,
        "india_states": INDIA_STATES_UTS,
        "state_districts": INDIA_STATE_DISTRICTS,
        "bihar_subdivisions": BIHAR_DISTRICT_SUBDIVISIONS,
        "subdivision_details": SUBDIVISION_DETAILS,
        "block_panchayats": BIHAR_BLOCK_PANCHAYATS,
        "subdivision_ulbs": SUBDIVISION_ULBS,
    }


def normalize_address(
    source: Dict[str, object],
    fallback: Dict[str, object] | None = None,
    default_country: str = "India",
) -> Dict[str, str]:
    """
    Normalize rural or urban address inputs into the standard global column set while
    preserving backward compatibility with all existing flat fields.
    """
    fb = fallback or {}

    def _pick(*keys: str, default: str = "") -> str:
        for k in keys:
            if hasattr(source, "get"):
                val = source.get(k)
                if val is not None:
                    s = str(val).strip()
                    if s != "":
                        return s
        for k in keys:
            val = fb.get(k)
            if val is not None and str(val).strip() != "":
                return str(val).strip()
        return default

    country = _pick("country", default=default_country) or default_country or "India"
    state = _pick("state", default=("Bihar" if country == "India" and not fb else ""))
    district = _pick("district", default=("Begusarai" if state == "Bihar" and not fb else ""))
    subdivision = _pick("subdivision", default=("Teghra" if district == "Begusarai" and not fb else ""))
    city_block = _pick("city_block", "block", "urban_local_body", "city", default="")
    police_station = _pick("police_station", "thana", default="")
    post_office = _pick("post_office", "post", default="")
    address_line = _pick("address_line", "village", "mohalla", "street", default="")
    postal_code = _pick("postal_code", "pincode", "zip_code", default="")[:16]

    return {
        "address_line": address_line,
        "post_office": post_office,
        "police_station": police_station,
        "city_block": city_block,
        "subdivision": subdivision,
        "district": district,
        "state": state,
        "country": country,
        "postal_code": postal_code,
    }


def validate_address_fields(
    addr: Dict[str, str],
    *,
    require_village: bool = False,
    require_pin: bool = False,
) -> Optional[str]:
    raw_village = str(addr.get("address_line") or "")
    non_space_village = re.sub(r"\s+", "", raw_village)
    if require_village and len(non_space_village) < 3:
        return "Village / Locality cannot be blank and must contain at least 3 characters."
    if raw_village.strip() and len(non_space_village) < 3:
        return "Village / Locality must contain at least 3 non-space characters."

    country = str(addr.get("country") or "India").strip()
    pin = str(addr.get("postal_code") or "").strip()
    if country == "India":
        if require_pin and not re.fullmatch(r"\d{6}", pin):
            return "PIN Code is required and must be exact 6 numeric digits."
        if pin and not re.fullmatch(r"\d{6}", pin):
            return "PIN Code must be exact 6 numeric digits."
    return None


def format_address_line(record: Dict[str, object]) -> str:
    parts = []
    labels = [
        ("address_line", ""),
        ("post_office", "PO: "),
        ("police_station", "PS: "),
        ("city_block", "Block/ULB: "),
        ("subdivision", "Subdiv: "),
        ("district", ""),
        ("state", ""),
        ("country", ""),
        ("postal_code", "PIN: "),
    ]
    for key, prefix in labels:
        val = str(record.get(key) or "").strip()
        if val:
            parts.append(f"{prefix}{val}")
    return ", ".join(parts)
