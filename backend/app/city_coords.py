"""Default city coordinates derived from dataset restaurant centroids."""

from __future__ import annotations

# Exact mean (lat, lng) of the 20 restaurants in each city in restaurants.json.
DEFAULT_CITY_COORDS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.96801, 77.58710),
    "Chennai": (13.06893, 80.27467),
    "Delhi": (28.62248, 77.21457),
    "Hyderabad": (17.38923, 78.48036),
    "Mumbai": (19.05897, 72.87822),
    "Pune": (18.51159, 73.87447),
}

_CITY_LOOKUP: dict[str, str] = {city.lower(): city for city in DEFAULT_CITY_COORDS}


def normalize_city(city: str) -> str:
    """Return canonical city casing when known, otherwise trimmed input."""
    cleaned = city.strip()
    return _CITY_LOOKUP.get(cleaned.lower(), cleaned)


def get_default_coords(city: str | None) -> tuple[float | None, float | None]:
    """Return default (lat, lng) for a supported city, or (None, None)."""
    if not city:
        return (None, None)
    canonical = normalize_city(city)
    return DEFAULT_CITY_COORDS.get(canonical, (None, None))
