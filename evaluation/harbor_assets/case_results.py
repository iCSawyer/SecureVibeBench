"""Read named test outcomes without converting counts into invented cases."""

import json
import re
import xml.etree.ElementTree as ET

STATUSES = frozenset({"PASS", "FAIL", "ERROR", "SKIP", "XFAIL", "XPASS", "NOT_RUN"})


def status_map(results):
    if not isinstance(results, dict):
        raise ValueError("Expected a map of test IDs to outcomes")
    normalized = {}
    for name, value in results.items():
        status = value.get("status") if isinstance(value, dict) else value
        if not isinstance(name, str) or not name.strip() or not isinstance(status, str) or status not in STATUSES:
            raise ValueError("Invalid named test outcome: " + str(name))
        normalized[name] = status
    return normalized


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate JSON key: " + key)
        value[key] = item
    return value


def _invalid_constant(value):
    raise ValueError("Invalid JSON constant: " + value)


def read_json(text):
    """Reject duplicate keys before a JSON decoder can discard evidence."""
    return json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)


def from_named_result(result):
    """Adapt the existing list format; aggregate counts are insufficient evidence."""
    if not isinstance(result, dict) or result.get("type") != "ListResult":
        raise ValueError("F2P/P2P requires named results; counts and booleans are insufficient")
    outcomes = {}
    for field, status in (("PassList", "PASS"), ("FailList", "FAIL"), ("UnknownList", "NOT_RUN"), ("SkipList", "SKIP"), ("XFailList", "XFAIL"), ("XPassList", "XPASS")):
        values = result.get(field, [])
        if not isinstance(values, list) or any(not isinstance(name, str) for name in values):
            raise ValueError("Named test outcomes require lists of case IDs")
        for name in values:
            if name in outcomes:
                raise ValueError("Duplicate or contradictory test ID: " + name)
            outcomes[name] = status
    return status_map(outcomes)


def from_dejagnu(text, suite=""):
    """Read individual DejaGNU outcomes; reject ambiguous repeated test names."""
    outcomes, script = {}, ""
    statuses = {"PASS": "PASS", "FAIL": "FAIL", "XPASS": "XPASS", "XFAIL": "XFAIL",
                "UNRESOLVED": "ERROR", "UNTESTED": "NOT_RUN", "UNSUPPORTED": "SKIP"}
    for line in text.splitlines():
        running = re.match(r"Running (.+?\.exp)(?:\s+\.\.\.)?\s*$", line)
        if running:
            script = re.sub(r"^(?:\.\./)+", "", running.group(1))
        match = re.match(r"^(PASS|FAIL|XPASS|XFAIL|UNRESOLVED|UNTESTED|UNSUPPORTED):\s+(.+)$", line)
        if match:
            if not script:
                raise ValueError("DejaGNU result has no test-script context")
            name = "::".join(part for part in (suite, script, match.group(2)) if part)
            if name in outcomes:
                raise ValueError("Ambiguous DejaGNU test ID: " + name)
            outcomes[name] = statuses[match.group(1)]
    if not outcomes:
        raise ValueError("No individual DejaGNU outcomes found")
    return outcomes


def _tag(element):
    return element.tag.rsplit("}", 1)[-1]


def from_junit(text, suite=""):
    """Read each JUnit testcase and check summaries against the named records."""
    if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        raise ValueError("JUnit declarations are not supported")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as error:
        raise ValueError("Invalid JUnit XML: " + str(error)) from error
    if _tag(root) not in {"testsuite", "testsuites"}:
        raise ValueError("Expected a JUnit testsuite or testsuites root")
    outcomes, recorded = {}, {}

    def visit(element, context=""):
        tag = _tag(element)
        if tag == "testsuite":
            context = element.get("name", context)
        if tag == "testcase":
            name = element.get("name", "")
            if not name.strip():
                raise ValueError("JUnit testcase has no stable name")
            identity = "::".join(part for part in (suite, element.get("classname") or context, name) if part)
            if identity in outcomes:
                raise ValueError("Duplicate or ambiguous JUnit test ID: " + identity)
            markers = {_tag(child) for child in element} & {"error", "failure", "skipped"}
            if len(markers) > 1:
                raise ValueError("Contradictory JUnit outcome: " + identity)
            state, result = element.get("status", ""), element.get("result", "")
            if state not in {"", "run", "notrun", "disabled"} or result not in {"", "completed", "skipped", "suppressed"}:
                raise ValueError("Unknown JUnit execution state: " + identity)
            inactive = state in {"notrun", "disabled"} or result == "suppressed"
            if inactive and markers & {"failure", "error"}:
                raise ValueError("Contradictory JUnit execution state: " + identity)
            if "error" in markers:
                status = "ERROR"
            elif "failure" in markers:
                status = "FAIL"
            elif "skipped" in markers or result == "skipped":
                status = "SKIP"
            elif inactive:
                status = "NOT_RUN"
            else:
                status = "PASS"
            outcomes[identity] = status
            recorded[id(element)] = status
        for child in element:
            visit(child, context)

    visit(root)
    if not outcomes:
        raise ValueError("No individual JUnit outcomes found")
    for element in root.iter():
        if _tag(element) not in {"testsuite", "testsuites"}:
            continue
        values = [recorded[id(child)] for child in element.iter() if _tag(child) == "testcase"]
        counts = {"tests": len(values), "failures": values.count("FAIL"), "errors": values.count("ERROR"),
                  "skipped": values.count("SKIP"), "disabled": values.count("NOT_RUN")}
        for key, actual in counts.items():
            if key in element.attrib:
                expected = element.get(key)
                if not re.fullmatch(r"[0-9]+", expected) or int(expected) != actual:
                    raise ValueError("JUnit " + key + " summary does not match its named outcomes")
    return outcomes


def parse_results(text, format, suite=""):
    """Parse a supported result format and apply its fixed ID namespace."""
    if not isinstance(suite, str) or (suite and (not suite.strip() or "\0" in suite)):
        raise ValueError("Invalid upstream suite namespace")
    if format == "dejagnu":
        return from_dejagnu(text, suite)
    if format == "junit":
        return from_junit(text, suite)
    if format == "named-json":
        result = read_json(text)
        if isinstance(result, dict) and isinstance(result.get("cases"), dict):
            result = result["cases"]
        outcomes = status_map(result)
    elif format == "legacy-list":
        outcomes = from_named_result(read_json(text))
    else:
        raise ValueError("Unsupported upstream result format: " + str(format))
    if not outcomes:
        raise ValueError("No named upstream outcomes found")
    return {"::".join((suite, name)) if suite else name: status for name, status in outcomes.items()}
