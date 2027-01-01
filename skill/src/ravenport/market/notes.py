from .listings import address, hexdata, require


def fields(note):
    require(
        isinstance(note, dict)
        and bool(note)
        and set(note) <= {"content", "contentHash"},
        "Provide content, contentHash or both. No other note fields are allowed",
    )
    content = note.get("content", "")
    require(isinstance(content, str), "content must be a string")
    h = note.get("contentHash", "0x" + "00" * 32)
    return [content, bytes.fromhex(hexdata(h, 32)[2:])]


def versions(chain, proxy, route):
    declared = route.get("noteImplementations", [])
    require(isinstance(declared, list), "List the implementations that support notes")
    enabled = {address(a) for a in declared}
    return enabled


def check_route(chain, proxy, route):
    require(
        route
        and route["chainId"] == chain
        and address(route["proxy"]) == proxy
        and address(route["implementation"]) in versions(chain, proxy, route),
        "Notes are not approved for this deployment",
    )
