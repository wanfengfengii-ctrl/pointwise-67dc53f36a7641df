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


def post_status(benches, bench, path, body):
    status, reply = benches.post(bench, path, body)
    return status, reply


def trial_return_cycle(benches):
    """Return a trial mounting and reinstall the repaired piece on the freed slot."""
    staged = stage_panel(benches, returnable=True)
    release = staged["release"]
    install = staged["installation"]
    if not release["dispatch"]["returnable"]:
        raise AssertionError("The trial dispatch did not record its returnable flag")
    empty = post(benches, BETA, "/benches/beta/strokes",
                 stroke_body(install["initial_version"], "trial-empty", x=1))
    if empty["changed"]:
        raise AssertionError("An empty clear must not count as a real modification")

    # Beta returns while Alpha is stopped; the piece stays locked on Alpha.
    benches.stop(ALPHA)
    returned = post(benches, BETA, "/benches/beta/returns", {
        "request_id": "trial-return", "dispatch_id": release["dispatch_id"],
        "installation_id": install["installation_id"]})
    receipt = returned["return_receipt"]
    beta_gone, _ = post_status(benches, BETA, INSTALL_PATH, staged["installation_request"])
    if beta_gone != 201:
        raise AssertionError("A same-parameter installation retry should replay the first receipt")
    lookup = benches.get(BETA, PIECE_PATH)
    if lookup[0] != 404:
        raise AssertionError("Beta must not see a returned tenancy's current piece")

    # Accept the return on Alpha while Beta is stopped.
    benches.start(ALPHA)
    if get(benches, ALPHA, PIECE_PATH)["editable"]:
        raise AssertionError("Alpha must stay stopped until the return is accepted")
    benches.stop(BETA)
    accepted = post(benches, ALPHA, "/dispatch-returns",
                    {"request_id": "trial-accept", "return_receipt": receipt})
    restored = get(benches, ALPHA, PIECE_PATH)
    if not restored["editable"] or restored["version"] != accepted["version"]:
        raise AssertionError("Accepting the return must restore a new editable working version")
    repair = post(benches, ALPHA, "/benches/alpha/strokes",
                  stroke_body(restored["version"], "trial-repair", x=1, color="yellow"))
    renewed = post(benches, ALPHA, PROOF_PATH, {"version": repair["version"]})
    ordinary = post(benches, ALPHA, "/dispatches", {
        "request_id": "trial-resend", "piece_id": PIECE, "proof_id": renewed["proof_id"],
        "destination_bench": BETA})
    if ordinary["dispatch"]["returnable"]:
        raise AssertionError("A resend after a return must be an ordinary dispatch")
    benches.start(BETA)
    remounted = post(benches, BETA, INSTALL_PATH, {
        "request_id": "trial-remount", "slot": "wall-left", "dispatch": ordinary["dispatch"]})
    if remounted["initial_version"] == install["initial_version"]:
        raise AssertionError("A reinstall must not reuse the old tenancy's working version")
    stale = benches.post(BETA, "/benches/beta/strokes", {
        "request_id": "trial-stale", "piece_id": PIECE, "version": install["initial_version"],
        "x": 0, "y": 1, "layer": "base", "action": "paint", "color": "blue"})
    if stale[0] != 409:
        raise AssertionError("The old tenancy version must not seed a fresh tenancy")
    spent_return = benches.post(ALPHA, "/dispatch-returns",
                                {"request_id": "trial-reuse", "return_receipt": receipt})
    if spent_return[0] != 409:
        raise AssertionError("A spent return receipt must not restore the new dispatch")
    renumbered = dict(release["dispatch"])
    renumbered["dispatch_id"] = f"{ALPHA}:" + "0" * 32
    renumbered_status, _ = post_status(benches, BETA, INSTALL_PATH, {
        "request_id": "trial-renumber", "slot": "wall-right", "dispatch": renumbered})
    if renumbered_status != 409:
        raise AssertionError("An old package renumbered onto a free slot must be refused")
    return {"return": returned, "accepted": accepted, "restored_version": restored["version"],
            "ordinary_dispatch": ordinary["dispatch_id"], "remount": remounted,
            "old_version_rejected": stale[0], "spent_return_rejected": spent_return[0],
            "renumbered_old_package_rejected": renumbered_status}


def trial_edit_refusal(benches):
    """A mounting that received any real edit cannot be returned."""
    staged = stage_panel(benches, returnable=True)
    release = staged["release"]
    install = staged["installation"]
    # Repaint the hidden bottom under the yellow top and add-then-clear another cell.
    hidden = post(benches, BETA, "/benches/beta/strokes",
                  stroke_body(install["initial_version"], "trial-hidden", color="blue"))
    added = post(benches, BETA, "/benches/beta/strokes",
                 stroke_body(hidden["version"], "trial-added", x=1, color="yellow"))
    cleared = post(benches, BETA, "/benches/beta/strokes",
                   stroke_body(added["version"], "trial-added-clear", x=1, color=None))
    status, refusal = post_status(benches, BETA, "/benches/beta/returns", {
        "request_id": "trial-refuse", "dispatch_id": release["dispatch_id"],
        "installation_id": install["installation_id"]})
    if status != 409 or refusal["error"] != "return_modified":
        raise AssertionError("A really edited mounting must be refused a return")
    if get(benches, BETA, PIECE_PATH)["version"] != cleared["version"]:
        raise AssertionError("A refused return must leave the mounting intact")
    return {"status": status, "error": refusal["error"]}


def main():
    with DualBench() as benches:
        observed = observe(benches)
    with DualBench() as benches:
        observed["trial_return"] = trial_return_cycle(benches)
    with DualBench() as benches:
        observed["edit_refusal"] = trial_edit_refusal(benches)
    print(json.dumps(observed, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
