import requests


def get_json(url: str, **kwargs):
    """GET a URL and return the parsed JSON body."""
    print(url)
    response = requests.get(url, **kwargs)
    response.raise_for_status()
    return response.json()
