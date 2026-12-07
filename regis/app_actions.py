"""Resolve and verify per-user Flatpak transactions before deployment."""

import re


def _installation():
    import gi

    gi.require_version("Flatpak", "1.0")
    from gi.repository import Flatpak

    return Flatpak.Installation.new_user(None)


def installed(installation):
    return {r.format_ref(): (r.get_origin(), r.get_commit())
            for r in installation.list_installed_refs(None)}


def _source(installation, name):
    remote = installation.get_remote_by_name(name, None)
    if remote.get_disabled() or not remote.get_gpg_verify():
        raise ValueError("A configured, enabled remote with signature verification is required")
    return remote.get_url()


def observed(details):
    current = installed(_installation())
    results = {}
    for item in details["packages"]:
        target = None if item["operation"] == "uninstall" else (item["remote"], item["commit"])
        actual = current.get(item["ref"])
        results[item["ref"]] = "verified" if actual == target else "unverified"
    return results


def transaction(action, expected=None, check=None):
    installation = _installation()
    from gi.repository import Flatpak, Gio, GLib

    op, ref, remote = action["op"], action["ref"], action["remote"]
    if (not re.fullmatch(r"app/[a-zA-Z0-9_.-]+/[a-zA-Z0-9_]+/[a-zA-Z0-9_.-]+", ref)
            or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", remote)):
        raise ValueError("Specify a configured user remote and full app/ID/architecture/branch ref")
    if "commit" in action and not re.fullmatch(r"[0-9a-f]{64}", action["commit"]):
        raise ValueError("Invalid commit")
    source = _source(installation, remote)
    previous = installed(installation)
    if op != "install_app" and previous.get(ref, (None,))[0] != remote:
        raise ValueError("The installed app must come from the selected remote")
    tx = Flatpak.Transaction.new_for_installation(installation, None)
    tx.set_no_interaction(True)
    if op == "install_app":
        tx.add_install(remote, ref, None)
    elif op == "remove_app":
        tx.add_uninstall(ref)
    else:
        tx.add_update(ref, None, action.get("commit"))
    cancel = Gio.Cancellable()
    details = {}
    errors = []

    def ready(tx):
        # GI signal exceptions otherwise disappear at the C callback boundary.
        try:
            operations = []
            current = installed(_installation())
            for item in tx.get_operations():
                name = item.get_ref()
                old_origin, old_commit = current.get(name, (None, None))
                origin = item.get_remote() or old_origin
                kind = item.get_operation_type().value_nick
                metadata = item.get_metadata()
                operations.append({
                    "ref": name, "operation": kind, "remote": origin,
                    "url": _source(installation, origin),
                    "previous": old_commit, "previous_remote": old_origin,
                    "commit": item.get_commit() if kind != "uninstall" else None,
                    "metadata": metadata.to_data()[0] if metadata else "",
                })
            main = next((item for item in operations if item["ref"] == ref), None)
            if not main or main["remote"] != remote or main["url"] != source:
                raise ValueError("No matching app change was resolved")
            details["packages"] = operations
            if expected is None:
                return False
            if details != expected:
                raise ValueError("Package versions, dependencies or permissions changed. Review again.")
            check()
            return True
        except Exception as error:
            errors.append(str(error))
            return False

    def starting(tx, operation, progress):
        try:
            check()
        except Exception as error:
            errors.append(str(error))
            cancel.cancel()

    tx.connect("ready", ready)
    tx.connect("new-operation", starting)
    tx.connect("operation-error", lambda *args: False)
    tx.connect("add-new-remote", lambda *args: False)
    try:
        tx.run(cancel)
    except GLib.Error as error:
        # Returning False from ready intentionally aborts the preview.
        if expected is not None or not details:
            raise ValueError(errors[0] if errors else error.message) from error
    if errors:
        raise ValueError(errors[0])
    if not details:
        raise ValueError("No package changes")
    if expected is not None:
        if "unverified" in observed(details).values():
            raise ValueError("Cannot verify all packages. Check installed versions.")
    return details
