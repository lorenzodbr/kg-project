"""Clean every project dataset and write *_cleaned files to Datasets/Cleaned/.

Inputs (never modified):
  Datasets/Translated/: beds_translated.csv, Pharmacy_translated.csv,
    rsa_translated.csv, PublicHealthCentres_translated.csv
  Datasets/Raw/: NIL.csv, NIL.geojson, municipi.csv, ds379_municipi_label.geojson,
    and the ATM GTFS feed in AziendaTransportMilanesi/ (stop_times read from
    stop_times.txt.gz).

Outputs: *_cleaned.csv / *_cleaned.geojson files plus CLEANING_LOG.md,
all in Datasets/Cleaned/.

All distance and buffer calculations use EPSG:32632 (UTM 32N, metres).
Run from anywhere:  python scripts/clean_datasets.py
"""

import re
from pathlib import Path

import geopandas as gpd
import pandas as pd

# ---------------------------------------------------------------------------
# Manual fixes for the RSA file. Fill in by hand if coordinates are found later,
# keyed by facility_code. Example:
#   "321000532": {"latitude": "45.0", "longitude": "9.0", "municipio": "1", "nil_id": "1"},
MANUAL_FIXES = {}
# ---------------------------------------------------------------------------

PROJECT_DIR = Path(__file__).resolve().parent.parent
DATA = PROJECT_DIR / "Datasets"
RAW = DATA / "Raw"
TRANSLATED = DATA / "Translated"
CLEANED = DATA / "Cleaned"
GTFS = RAW / "AziendaTransportMilanesi"
METRIC_CRS = "EPSG:32632"
WGS84 = "EPSG:4326"
HOSPITAL_YEAR = "2023"
NON_CLINICAL_SPECIALTIES = {"2", "98", "67", "51", "60"}
BORDER_BUFFER_M = 500

LOG = []      # one dict per dataset, written to CLEANING_LOG.md
CHECKS = []   # (check, expected, actual)


# --------------------------------------------------------------------------- helpers
def read(path, sep=",", usecols=None):
    """Read every column as text so identifiers keep leading zeros and never get '.0'."""
    return pd.read_csv(path, sep=sep, dtype=str, keep_default_na=False,
                       encoding="utf-8-sig", usecols=usecols)


def clean_text(df):
    """Strip spaces and collapse repeated spaces in every text column."""
    for col in df.columns:
        if df[col].dtype == object or pd.api.types.is_string_dtype(df[col]):
            df[col] = df[col].astype(str).str.strip().str.replace(r"\s{2,}", " ", regex=True)
    return df


def clean_ids(df, cols):
    for col in cols:
        df[col] = df[col].astype(str).str.strip().str.replace(r"\.0$", "", regex=True)
    return df


def to_num(series):
    return pd.to_numeric(series.replace("", pd.NA), errors="coerce")


def write_csv(df, path):
    assert "_cleaned" in path.name, f"refusing to write a non-cleaned file: {path}"
    df.to_csv(path, index=False, encoding="utf-8")
    return path


def check(name, expected, actual):
    CHECKS.append((name, expected, actual))


def describe_dropped(df, cols):
    """Say why each dropped column is safe to drop (empty / constant / other)."""
    notes = []
    for col in cols:
        values = df[col].replace("", pd.NA).dropna().unique()
        if len(values) == 0:
            notes.append(f"{col} (empty)")
        elif len(values) == 1 and df[col].ne("").all():
            notes.append(f"{col} (constant: {values[0]})")
        else:
            notes.append(col)
    return notes


def new_entry(name, inputs, in_rows):
    entry = {"name": name, "inputs": inputs, "in_rows": in_rows,
             "outputs": [], "kept": [], "dropped": [], "steps": []}
    LOG.append(entry)
    return entry


def rel(path):
    return str(path.relative_to(PROJECT_DIR).as_posix())


# --------------------------------------------------------------------------- 1 hospitals
def clean_hospitals():
    src = TRANSLATED / "beds_translated.csv"
    df = clean_text(read(src))
    log = new_entry("Hospitals (beds)", [rel(src)], len(df))
    df = clean_ids(df, ["facility_code", "facility_subcode", "municipio", "nil_id",
                        "specialty_code", "health_authority_code", "year"])
    df["hospital_key"] = df["facility_code"].where(
        df["facility_subcode"] == "", df["facility_code"] + "-" + df["facility_subcode"])

    # Fill missing location fields from the same facility's most recent earlier year with coordinates.
    loc_cols = ["address_geocoded", "postcode", "municipio", "nil_id", "latitude", "longitude"]
    missing = df["latitude"] == ""
    original = df.copy()  # donors come only from rows that had coordinates in the source
    filled_rows, filled_target_year, fills = 0, 0, {}
    for idx in df.index[missing]:
        key, year = df.at[idx, "hospital_key"], int(df.at[idx, "year"])
        donors = original[(original["hospital_key"] == key) & (original["latitude"] != "")
                          & (original["year"].astype(int) < year)]
        if donors.empty:
            continue
        donor = donors.loc[donors["year"].astype(int).idxmax()]
        for col in loc_cols:
            if df.at[idx, col] == "":
                df.at[idx, col] = donor[col]
        filled_rows += 1
        in_target = df.at[idx, "year"] == HOSPITAL_YEAR
        filled_target_year += in_target
        info = fills.setdefault(key, {"name": df.at[idx, "facility_name"], "years": set(),
                                      "donor": donor["year"], "target_rows": 0})
        info["years"].add(df.at[idx, "year"])
        info["target_rows"] += in_target
    log["steps"].append(
        f"Filled {', '.join(loc_cols)} on {filled_rows} rows (all years) where latitude was empty, "
        f"from the same hospital's most recent earlier year with coordinates in the source; "
        f"{filled_target_year} of these rows are in {HOSPITAL_YEAR}.")
    for key, info in sorted(fills.items()):
        log["steps"].append(
            f"  {key} {info['name']}: filled years {', '.join(sorted(info['years']))} from "
            f"{info['donor']} ({info['target_rows']} rows in {HOSPITAL_YEAR})")
    check(f"Hospital rows filled in {HOSPITAL_YEAR}", 22, filled_target_year)
    check(f"Hospitals with filled location in {HOSPITAL_YEAR}", 3,
          sum(1 for i in fills.values() if i["target_rows"]))

    latest = df["year"].astype(int).max()
    log["steps"].append(f"Latest year in file: {latest}.")
    before = len(df)
    df = df[df["year"] == HOSPITAL_YEAR].copy()
    log["steps"].append(f"Kept year {HOSPITAL_YEAR} only: {before} -> {len(df)} rows.")
    still_missing = (df["latitude"] == "").sum()
    log["steps"].append(f"{HOSPITAL_YEAR} rows still without coordinates after fill: {still_missing}.")

    keep = ["hospital_key", "facility_code", "facility_subcode", "facility_name", "facility_type",
            "address_geocoded", "postcode", "municipio", "nil_id", "latitude", "longitude",
            "specialty_code", "specialty", "specialty_type", "beds_total", "year",
            "health_authority_code"]
    dropped = [c for c in df.columns if c not in keep]
    log["dropped"] = describe_dropped(df, dropped)
    df = df[keep].rename(columns={"address_geocoded": "address"})
    log["steps"].append("Renamed address_geocoded (from address_MI) to address; raw address dropped.")
    df["beds_total"] = to_num(df["beds_total"]).astype("Int64")

    check(f"Hospital rows {HOSPITAL_YEAR}", 356, len(df))
    check("Hospitals (code+subcode)", 32, df["hospital_key"].nunique())
    check("Specialties", 51, df["specialty_code"].nunique())

    # a) one row per hospital
    hosp_cols = ["hospital_key", "facility_code", "facility_subcode", "facility_name", "facility_type",
                 "address", "postcode", "municipio", "nil_id", "latitude", "longitude",
                 "health_authority_code", "year"]
    varying = [c for c in hosp_cols if df.groupby("hospital_key")[c].nunique().gt(1).any()]
    if varying:
        log["steps"].append(f"WARNING: these hospital attributes vary across a hospital's rows "
                            f"(first value kept): {varying}")
    hospitals = df.groupby("hospital_key", sort=True).agg(
        {**{c: "first" for c in hosp_cols if c != "hospital_key"}, "beds_total": "sum"}).reset_index()
    out_a = write_csv(hospitals, CLEANED / "beds_cleaned.csv")

    # b) one row per specialty
    per_code = df.groupby("specialty_code").agg(
        n_names=("specialty", "nunique"), n_types=("specialty_type", "nunique"))
    bad = per_code[(per_code.n_names > 1) | (per_code.n_types > 1)]
    check("Specialty codes with >1 name or type", 0, len(bad))
    specs = (df[["specialty_code", "specialty", "specialty_type"]].drop_duplicates("specialty_code")
             .sort_values("specialty_code", key=lambda s: s.astype(int)))
    specs["is_clinical_specialty"] = ~specs["specialty_code"].isin(NON_CLINICAL_SPECIALTIES)
    check("Non-clinical specialty codes found", 5, (~specs["is_clinical_specialty"]).sum())
    out_b = write_csv(specs, CLEANED / "medical_specialties_cleaned.csv")

    # c) hospital x specialty
    hs = df[["hospital_key", "specialty_code", "beds_total"]]
    check("Duplicate hospital-specialty pairs", 0, hs.duplicated(["hospital_key", "specialty_code"]).sum())
    out_c = write_csv(hs, CLEANED / "hospital_specialty_cleaned.csv")

    log["kept"] = list(df.columns)
    log["outputs"] = [(rel(out_a), len(hospitals)), (rel(out_b), len(specs)), (rel(out_c), len(hs))]
    log["steps"].append("beds_cleaned: beds_total = sum of the hospital's 2023 specialty rows.")
    log["steps"].append(f"medical_specialties_cleaned: is_clinical_specialty is False for codes "
                        f"{sorted(NON_CLINICAL_SPECIALTIES, key=int)}.")
    return hospitals


# --------------------------------------------------------------------------- 2 pharmacies
def clean_pharmacies():
    src = TRANSLATED / "Pharmacy_translated.csv"
    df = clean_text(read(src))
    log = new_entry("Pharmacies", [rel(src)], len(df))
    df = clean_ids(df, ["pharmacy_code", "municipio", "nil_id"])
    keep = ["pharmacy_code", "pharmacy_name", "address", "postcode", "municipio", "nil_id",
            "latitude", "longitude"]
    log["dropped"] = describe_dropped(df, [c for c in df.columns if c not in keep])
    df = df[keep]
    check("Pharmacy rows", 422, len(df))
    check("Duplicate pharmacy codes", 0, df["pharmacy_code"].duplicated().sum())
    check("Pharmacies without coordinates", 0, ((df.latitude == "") | (df.longitude == "")).sum())
    out = write_csv(df, CLEANED / "Pharmacy_cleaned.csv")
    log["kept"], log["outputs"] = keep, [(rel(out), len(df))]
    return df


# --------------------------------------------------------------------------- 3 RSA
def clean_rsa():
    src = TRANSLATED / "rsa_translated.csv"
    df = clean_text(read(src))
    log = new_entry("Nursing homes (RSA)", [rel(src)], len(df))
    df = clean_ids(df, ["facility_code", "municipio", "nil_id"])
    keep = ["facility_code", "facility_name", "address", "postcode", "municipio", "nil_id",
            "latitude", "longitude", "operator_name", "phone"]
    place_cols = ["authorised_places", "accredited_non_contracted_places"]
    for col in place_cols:
        log["steps"].append(f"{col}: values {sorted(df[col].unique())} (dropped).")
    log["dropped"] = describe_dropped(df, [c for c in df.columns if c not in keep])
    df = df[keep].copy()

    applied = 0
    for code, fix in MANUAL_FIXES.items():
        mask = df["facility_code"] == str(code)
        for col, value in fix.items():
            df.loc[mask, col] = str(value)
        applied += mask.sum()
    log["steps"].append(f"MANUAL_FIXES entries: {len(MANUAL_FIXES)}; rows changed: {applied}.")

    df["has_coordinates"] = (df["latitude"] != "") & (df["longitude"] != "")
    no_coord = df.loc[~df["has_coordinates"], ["facility_code", "facility_name", "address"]]
    log["steps"].append("Rows without coordinates (kept, not geocoded): "
                        + ("; ".join(" ".join(r) for r in no_coord.values) or "none"))
    check("RSA rows", 14, len(df))
    check("RSA rows without coordinates", 1 if not MANUAL_FIXES else 0, len(no_coord))
    out = write_csv(df, CLEANED / "rsa_cleaned.csv")
    log["kept"], log["outputs"] = list(df.columns), [(rel(out), len(df))]
    return df


# --------------------------------------------------------------------------- 4 public health centres
def clean_phc():
    src = TRANSLATED / "PublicHealthCentres_translated.csv"
    df = clean_text(read(src))
    log = new_entry("Public health centres", [rel(src)], len(df))
    df = clean_ids(df, ["facility_code", "municipio", "nil_id", "operator_code"])
    keep = ["facility_code", "facility_name", "address", "postcode", "municipio", "nil_id",
            "latitude", "longitude", "operator_code", "operator_name"]
    log["dropped"] = describe_dropped(df, [c for c in df.columns if c not in keep])
    df = df[keep].copy()
    df["operator_code_short"] = df["operator_code"].str.replace(r"^030", "", regex=True)
    log["steps"].append("Added operator_code_short = operator_code without the leading '030' "
                        f"(values: {sorted(df.operator_code_short.unique())}).")
    check("Public health centre rows", 17, len(df))
    check("Duplicate public health centre codes", 0, df["facility_code"].duplicated().sum())
    check("Public health centres without coordinates", 0,
          ((df.latitude == "") | (df.longitude == "")).sum())
    out = write_csv(df, CLEANED / "PublicHealthCentres_cleaned.csv")
    log["kept"], log["outputs"] = list(df.columns), [(rel(out), len(df))]
    return df


# --------------------------------------------------------------------------- 5 NIL
def clean_nil(healthcare):
    src_csv, src_geo = RAW / "NIL.csv", RAW / "NIL.geojson"
    df = clean_text(read(src_csv, sep=";"))
    log = new_entry("NIL neighbourhoods", [rel(src_csv), rel(src_geo)], len(df))
    rename = {"ID_NIL": "nil_id", "NIL": "nil_name"}
    df = clean_ids(df.rename(columns=rename), ["nil_id"])
    df["area_km2"] = to_num(df["Shape_Area"]) / 1_000_000
    keep = ["nil_id", "nil_name", "area_km2"]
    log["dropped"] = describe_dropped(df, [c for c in df.columns if c not in keep])
    df = df[keep]
    out_csv = write_csv(df, CLEANED / "NIL_cleaned.csv")

    geo = gpd.read_file(src_geo).rename(columns=rename)
    geo = clean_ids(clean_text(geo.astype({"nil_id": str})), ["nil_id"])
    geo["area_km2"] = pd.to_numeric(geo["Shape_Area"]) / 1_000_000
    geo = geo[keep + ["geometry"]]
    out_geo = CLEANED / "NIL_cleaned.geojson"
    assert "_cleaned" in out_geo.name
    geo.to_file(out_geo, driver="GeoJSON")

    measured = geo.to_crs(METRIC_CRS).area.sum() / 1e6
    log["steps"].append(f"Renamed ID_NIL -> nil_id, NIL -> nil_name; area_km2 = Shape_Area / 1,000,000. "
                        f"Total area_km2 = {df.area_km2.sum():.1f}; area measured from geometry "
                        f"in {METRIC_CRS} = {measured:.1f} km2.")
    check("NIL rows (CSV)", 88, len(df))
    check("NIL features (GeoJSON)", 88, len(geo))
    check("NIL total area km2 (~181.8)", 181.8, round(df.area_km2.sum(), 1))

    known = set(df["nil_id"])
    for name, frame in healthcare.items():
        ids = set(frame["nil_id"]) - {""}
        unknown = sorted(ids - known, key=lambda x: int(x) if x.isdigit() else 0)
        check(f"{name}: nil_id values not in NIL dataset", 0, len(unknown))
        if unknown:
            log["steps"].append(f"WARNING: {name} uses nil_id not in NIL: {unknown}")
    log["kept"] = keep + ["geometry (GeoJSON only)"]
    log["outputs"] = [(rel(out_csv), len(df)), (rel(out_geo), len(geo))]
    return geo


# --------------------------------------------------------------------------- 6 municipi
def clean_municipi():
    src_csv, src_geo = RAW / "municipi.csv", RAW / "ds379_municipi_label.geojson"
    if not (src_csv.exists() and src_geo.exists()):
        print("MUNICIPI: municipi.csv and/or ds379_municipi_label.geojson missing in Datasets/; "
              "step skipped. Please add them.")
        return None
    df = clean_text(read(src_csv, sep=";"))
    log = new_entry("Municipi", [rel(src_csv), rel(src_geo)], len(df))
    df = clean_ids(df.rename(columns={"MUNICIPIO": "municipio"}), ["municipio"])
    df["area_km2"] = to_num(df["AREA"]) / 1_000_000
    keep = ["municipio", "area_km2"]
    log["dropped"] = describe_dropped(df, [c for c in df.columns if c not in keep])
    df = df[keep].sort_values("municipio", key=lambda s: s.astype(int))
    out_csv = write_csv(df, CLEANED / "municipi_cleaned.csv")

    geo = gpd.read_file(src_geo).rename(columns={"MUNICIPIO": "municipio"})
    geo["municipio"] = geo["municipio"].astype(str).str.replace(r"\.0$", "", regex=True)
    geo["area_km2"] = pd.to_numeric(geo["AREA"]) / 1_000_000
    geo = geo[keep + ["geometry"]].sort_values("municipio", key=lambda s: s.astype(int))
    out_geo = CLEANED / "municipi_cleaned.geojson"
    geo.to_file(out_geo, driver="GeoJSON")

    measured = geo.to_crs(METRIC_CRS).area.sum() / 1e6
    log["steps"].append(f"municipio = MUNICIPIO (not OBJECTID); area_km2 = AREA / 1,000,000 "
                        f"(Shape_Area not used). Total = {df.area_km2.sum():.1f} km2; measured from "
                        f"geometry in {METRIC_CRS} = {measured:.1f} km2.")
    check("Municipi rows", 9, len(df))
    check("Municipi total area km2 (~181.8)", 181.8, round(df.area_km2.sum(), 1))
    log["kept"] = keep + ["geometry (GeoJSON only)"]
    log["outputs"] = [(rel(out_csv), len(df)), (rel(out_geo), len(geo))]
    return geo


# --------------------------------------------------------------------------- 7 GTFS
def clean_gtfs(nil_geo, mun_geo):
    # a) route-stop pairs
    trips = read(GTFS / "trips.txt", usecols=["trip_id", "route_id"])
    stop_times = read(GTFS / "stop_times.txt.gz", usecols=["trip_id", "stop_id"])
    pairs = (stop_times.merge(trips, on="trip_id", how="left")[["route_id", "stop_id"]]
             .drop_duplicates())
    no_route = pairs["route_id"].isna().sum()
    pairs = pairs.dropna()
    check("Route-stop pairs (all)", 7446, len(pairs))

    routes = clean_ids(clean_text(read(GTFS / "routes.txt")), ["route_id"])
    stops = clean_ids(clean_text(read(GTFS / "stops.txt")), ["stop_id"])

    # b) stops
    log = new_entry("ATM stops", [rel(GTFS / "stops.txt"), rel(GTFS / "trips.txt"),
                                  rel(GTFS / "stop_times.txt.gz"), rel(GTFS / "routes.txt")], len(stops))
    log["steps"].append(f"stop_times rows read: {len(stop_times)}; trips: {len(trips)}; "
                        f"stop_times rows with unknown trip_id: {no_route}; "
                        f"unique route-stop pairs: {len(pairs)}.")
    keep = ["stop_id", "stop_name", "stop_lat", "stop_lon", "wheelchair_boarding"]
    log["dropped"] = describe_dropped(stops, [c for c in stops.columns if c not in keep])
    stops = stops[keep].copy()

    raw_wb = stops["wheelchair_boarding"].value_counts().to_dict()
    stops["wheelchair_boarding"] = stops["wheelchair_boarding"].map(
        {"1": "accessible", "2": "not_accessible"}).fillna("unknown")
    log["steps"].append(f"wheelchair_boarding raw values {raw_wb} recoded to "
                        f"{stops.wheelchair_boarding.value_counts().to_dict()} "
                        "(1 = accessible, 2 = not_accessible, empty or 0 = unknown).")

    modes = pairs.merge(routes[["route_id", "route_type"]], on="route_id")
    for flag, rtype in [("is_bus", "3"), ("is_tram", "0"), ("is_metro", "1")]:
        served = set(modes.loc[modes.route_type == rtype, "stop_id"])
        stops[flag] = stops["stop_id"].isin(served)
    unserved = (~stops[["is_bus", "is_tram", "is_metro"]].any(axis=1)).sum()
    log["steps"].append(f"Mode flags from serving routes: bus {stops.is_bus.sum()}, tram "
                        f"{stops.is_tram.sum()}, metro {stops.is_metro.sum()}, bus+tram "
                        f"{(stops.is_bus & stops.is_tram).sum()}, served by no route {unserved}.")

    metro_name = stops["stop_name"].str.replace(r"\s+M[1-5]$", "", regex=True)
    stops["station_group"] = metro_name.where(stops["is_metro"], stops["stop_name"].str.lower())
    n_metro_stations = stops.loc[stops.is_metro, "station_group"].nunique()
    check("Metro stations (station_group)", 127, n_metro_stations)

    pts = gpd.GeoDataFrame(stops, geometry=gpd.points_from_xy(
        to_num(stops.stop_lon), to_num(stops.stop_lat)), crs=WGS84)
    j = gpd.sjoin(pts, nil_geo[["nil_id", "geometry"]].to_crs(WGS84), how="left", predicate="within")
    dup = j.index.duplicated().sum()
    j = j[~j.index.duplicated()]
    pts["nil_id"] = j["nil_id"].fillna("")
    if mun_geo is not None:
        j = gpd.sjoin(pts.drop(columns="nil_id"), mun_geo[["municipio", "geometry"]].to_crs(WGS84),
                      how="left", predicate="within")
        dup += j.index.duplicated().sum()
        pts["municipio"] = j[~j.index.duplicated()]["municipio"].fillna("")
    pts["in_milan"] = pts["nil_id"] != ""
    log["steps"].append(f"Spatial join to NIL and municipi (point within polygon); stops matching "
                        f"two polygons (first kept): {dup}.")
    check("Stops inside Milan", 3259, pts.in_milan.sum())
    check("Stops outside Milan", 1660, (~pts.in_milan).sum())

    milan = nil_geo.to_crs(METRIC_CRS).union_all()
    dist = pts.to_crs(METRIC_CRS).distance(milan)
    keep_mask = pts.in_milan | (dist <= BORDER_BUFFER_M)
    border_kept = (keep_mask & ~pts.in_milan).sum()
    check(f"Outside stops kept (within {BORDER_BUFFER_M} m of boundary, ~238)", 238, border_kept)
    log["steps"].append(f"Kept stops inside Milan or within {BORDER_BUFFER_M} m of the NIL boundary "
                        f"({METRIC_CRS}): {len(pts)} -> {keep_mask.sum()} "
                        f"({pts.in_milan.sum()} inside, {border_kept} near the border, "
                        f"{(~keep_mask).sum()} dropped).")
    stops = pd.DataFrame(pts[keep_mask].drop(columns="geometry"))
    out = write_csv(stops, CLEANED / "stops_cleaned.csv")
    log["kept"], log["outputs"] = list(stops.columns), [(rel(out), len(stops))]
    kept_stops = set(stops["stop_id"])

    # c) routes
    log = new_entry("ATM routes", [rel(GTFS / "routes.txt")], len(routes))
    keep = ["route_id", "route_short_name", "route_long_name", "route_type"]
    log["dropped"] = describe_dropped(routes, [c for c in routes.columns if c not in keep])
    routes = routes[keep].copy()
    routes["route_mode"] = routes["route_type"].map({"0": "tram", "1": "metro", "3": "bus"})
    unknown_types = routes.loc[routes.route_mode.isna(), "route_type"].unique()
    if len(unknown_types):
        log["steps"].append(f"WARNING: unknown route_type values left empty: {list(unknown_types)}")
    routes["route_mode"] = routes["route_mode"].fillna("")
    routes["line_label"] = routes["route_id"]
    serving = set(pairs.loc[pairs.stop_id.isin(kept_stops), "route_id"])
    removed = routes.loc[~routes.route_id.isin(serving)]
    routes = routes[routes.route_id.isin(serving)]
    log["steps"].append(f"route_mode from route_type; line_label = route_id "
                        f"(e.g. {', '.join(routes.route_id.head(3))}).")
    log["steps"].append(f"Removed routes serving no kept stop: {len(removed)} "
                        f"({', '.join(f'{r} [{m}]' for r, m in removed[['route_id', 'route_mode']].values)}).")
    inside = set(pts.loc[pts.in_milan, "stop_id"])
    never_enter = set(routes.route_id) | set(removed.route_id)
    never_enter = {r for r in never_enter if not pairs.loc[pairs.route_id == r, "stop_id"].isin(inside).any()}
    border_only = sorted(never_enter - set(removed.route_id))
    log["steps"].append(f"Routes with no stop inside Milan: {len(never_enter)}. Of these, "
                        f"{len(border_only)} are kept because they serve stops within "
                        f"{BORDER_BUFFER_M} m of the boundary: {', '.join(border_only)}.")
    check("Routes with no stop inside Milan", 15, len(never_enter))
    check(f"Routes removed (serve no kept stop, with {BORDER_BUFFER_M} m border rule)",
          15 - len(border_only), len(removed))
    out = write_csv(routes, CLEANED / "routes_cleaned.csv")
    log["kept"], log["outputs"] = list(routes.columns), [(rel(out), len(routes))]

    # d) route-stop
    log = new_entry("ATM route-stop links", [rel(GTFS / "trips.txt"), rel(GTFS / "stop_times.txt.gz")],
                    len(pairs))
    rs = pairs[pairs.route_id.isin(set(routes.route_id)) & pairs.stop_id.isin(kept_stops)]
    rs = rs.sort_values(["route_id", "stop_id"])
    log["steps"].append(f"Kept pairs whose route and stop were both kept: {len(pairs)} -> {len(rs)}.")
    out = write_csv(rs, CLEANED / "route_stop_cleaned.csv")
    log["kept"], log["outputs"] = ["route_id", "stop_id"], [(rel(out), len(rs))]

    # e) agency
    agency = clean_text(read(GTFS / "agency.txt"))
    log = new_entry("ATM agency", [rel(GTFS / "agency.txt")], len(agency))
    keep = ["agency_id", "agency_name", "agency_url"]
    log["dropped"] = describe_dropped(agency, [c for c in agency.columns if c not in keep])
    agency = agency[keep]
    out = write_csv(agency, CLEANED / "agency_cleaned.csv")
    log["kept"], log["outputs"] = keep, [(rel(out), len(agency))]

    # f) feed validity
    feed = read(GTFS / "feed_info.txt").iloc[0]
    log["steps"].append(f"Feed validity (feed_info.txt): start {feed.feed_start_date}, surface end "
                        f"{feed.surface_end_date}, metro end {feed.mm_end_date}, version "
                        f"{feed.feed_version}. Not cleaned (unused): calendar.txt, "
                        "calendar_dates.txt, shapes.txt, transfers.txt, feed_info.txt.")


# --------------------------------------------------------------------------- log
def write_log():
    lines = ["# Cleaning log", "", "Generated by `scripts/clean_datasets.py`. "
             "Raw and translated files are never modified.", ""]
    for e in LOG:
        lines += [f"## {e['name']}", "", f"- Input: {', '.join(f'`{i}`' for i in e['inputs'])}",
                  f"- Input rows: {e['in_rows']}"]
        lines += [f"- Output: `{o}` ({n} rows)" for o, n in e["outputs"]]
        lines += [f"- Columns kept: {', '.join(e['kept'])}",
                  f"- Columns dropped: {', '.join(e['dropped']) or 'none'}"]
        if e["steps"]:
            lines += ["- Steps:"] + [f"  - {s}" for s in e["steps"]]
        lines.append("")
    lines += ["## Expected vs actual", "", "| Check | Expected | Actual | |", "|---|---|---|---|"]
    for name, exp, act in CHECKS:
        lines.append(f"| {name} | {exp} | {act} | {'OK' if exp == act else 'DIFFERENT'} |")
    path = CLEANED / "CLEANING_LOG.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main():
    hospitals = clean_hospitals()
    pharmacies = clean_pharmacies()
    rsa = clean_rsa()
    phc = clean_phc()
    nil_geo = clean_nil({"hospitals": hospitals, "pharmacies": pharmacies,
                         "RSA": rsa, "public health centres": phc})
    mun_geo = clean_municipi()
    clean_gtfs(nil_geo, mun_geo)
    log_path = write_log()

    print("\nSUMMARY")
    for e in LOG:
        outs = ", ".join(f"{Path(o).name} ({n})" for o, n in e["outputs"])
        print(f"  {e['name']}: {e['in_rows']} in -> {outs}")
    print("\nEXPECTED vs ACTUAL")
    for name, exp, act in CHECKS:
        flag = "OK " if exp == act else "!! "
        print(f"  {flag}{name}: expected {exp}, got {act}")
    print(f"\nLog written to {rel(log_path)}")


if __name__ == "__main__":
    main()
