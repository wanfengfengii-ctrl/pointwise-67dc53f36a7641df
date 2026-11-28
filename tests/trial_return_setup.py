import json

from tests.dual_bench import ALPHA, BETA, PIECE, DualBench


PIECE_PATH = f"/pieces/{PIECE}"
PROOF_PATH = f"{PIECE_PATH}/proofs"
INSTALL_PATH = "/benches/beta/installations"


def get(benches, bench, path):
    status, reply = benches.get(bench, path)
    if status != 200:
        raise AssertionError((bench, path, status, reply))
    return reply


def post(benches, bench, path, body):
    status, reply = benches.post(bench, path, body)
    if status != 201:
        raise AssertionError((bench, path, status, reply))
    return reply


def stroke_body(version, request_id, *, x=0, layer="base", color=None):
    body = {"request_id": request_id, "piece_id": PIECE, "version": version,
            "x": x, "y": 0, "layer": layer, "action": "paint" if color else "clear"}
    if color is not None:
        body["color"] = color
    return body


def stage_panel(benches, *, returnable=False):
    start = get(benches, ALPHA, PIECE_PATH)
    source_strokes = "/benches/alpha/strokes"
    bottom = post(benches, ALPHA, source_strokes, stroke_body(start["version"], "panel-blue", color="blue"))
    top = post(benches, ALPHA, source_strokes,
               stroke_body(bottom["version"], "panel-yellow", layer="finish", color="yellow"))
    proof = post(benches, ALPHA, PROOF_PATH, {"version": top["version"]})
    dispatch_request = {"request_id": "panel-send", "piece_id": PIECE,
                        "proof_id": proof["proof_id"], "destination_bench": BETA}
    if returnable:
        dispatch_request["returnable"] = True
    release = post(benches, ALPHA, "/dispatches", dispatch_request)
    installation_request = {"request_id": "panel-mount", "slot": "wall-left", "dispatch": release["dispatch"]}
    installation = post(benches, BETA, INSTALL_PATH, installation_request)
    installed_proof = post(benches, BETA, PROOF_PATH, {"version": installation["initial_version"],
                                                    "comparison_id": proof["proof_id"]})
    return {"release": release, "installation": installation, "installation_request": installation_request,
            "source_proof": proof, "installed_proof": installed_proof, "bottom_id": bottom["mark_id"]}


def observe(benches):
    staged = stage_panel(benches)
    install = staged["installation"]
    before = staged["installed_proof"]
    if get(benches, ALPHA, PIECE_PATH)["editable"] or not get(benches, BETA, PIECE_PATH)["editable"]:
        raise AssertionError("Expected beta alone to be editable after installation")
    if before["cells"] != staged["source_proof"]["cells"] or before["changes"]:
        raise AssertionError("The installed view differs from the original confirmation")
    strokes = "/benches/beta/strokes"
    empty = post(benches, BETA, strokes, stroke_body(install["initial_version"], "panel-empty", x=1))
    if empty["changed"] or empty["version"] != install["initial_version"]:
        raise AssertionError("Clearing an empty cell changed the work")
    hidden = post(benches, BETA, strokes,
                  stroke_body(install["initial_version"], "panel-hidden", color="blue"))
    after = post(benches, BETA, PROOF_PATH, {"version": hidden["version"], "comparison_id": before["proof_id"]})
    if not hidden["changed"] or hidden["version"] == empty["version"] or hidden["mark_id"] == staged["bottom_id"]:
        raise AssertionError("The hidden repaint did not create a new original stroke")
    if after["cells"] != before["cells"] or after["changes"]:
        raise AssertionError("The hidden repaint changed the visible proof")
    if post(benches, BETA, INSTALL_PATH, staged["installation_request"]) != install:
        raise AssertionError("The retry did not return the first installation receipt")
    return {"installation": install, "empty_clear": empty, "hidden_repaint": hidden,
            "before": before, "after": after}


def main():
    with DualBench() as benches:
        print(json.dumps(observe(benches), ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
