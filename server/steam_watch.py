"""Read public Steam Store sale details for an exact game title."""
import requests

STORE = "https://store.steampowered.com"


def sale_for_title(title, country, timeout):
    """Return public sale facts or None when the title or sale is uncertain."""
    try:
        response = requests.get(
            STORE + "/api/storesearch/",
            params={"term": title, "l": "english", "cc": country},
            timeout=timeout, allow_redirects=False)
        if response.status_code != 200:
            return None
        matches = {
            item["id"] for item in response.json().get("items", [])
            if item.get("name", "").casefold() == title.casefold()
            and type(item.get("id")) is int
        }
        if len(matches) != 1:
            return None
        app_id = matches.pop()
        response = requests.get(
            STORE + "/api/appdetails",
            params={"appids": app_id, "cc": country},
            timeout=timeout, allow_redirects=False)
        if response.status_code != 200:
            return None
        result = response.json()[str(app_id)]
        if result.get("success") is not True:
            return None
        app = result["data"]
        price = app["price_overview"]
        discount = price["discount_percent"]
        if (app.get("type") != "game" or app.get("steam_appid") != app_id
                or app.get("name", "").casefold() != title.casefold()
                or type(discount) is not int or not 0 < discount <= 100
                or type(price["initial"]) is not int or type(price["final"]) is not int
                or not 0 <= price["final"] < price["initial"]):
            return None
        return {"title": app["name"], "discount": discount, "country": country,
                "url": f"{STORE}/app/{app_id}/"}
    except (requests.RequestException, KeyError, TypeError, ValueError, AttributeError):
        return None
