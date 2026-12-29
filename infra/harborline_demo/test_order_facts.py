"""ERP evidence tests using the commerce MCP wire names and simulated event chronology."""

# ruff: noqa: PT009
import unittest

import order_context as oc

POL, POD = "CNNGB", "GBFXT"
REF = "RO-1013"
SENT = "Your sample order RO-1013 has shipped."
WAITING = SENT + " We are still waiting for a firm arrival date."


def event(code, classifier, location, at):
    return dict(code=code, classifier=classifier, location=location, at=at)


def project(events):
    return [
        dict(
            eventCode=m["code"],
            eventType="TRANSPORT" if m["code"] in ("ARRI", "DEPA") else "EQUIPMENT",
            classifier=m["classifier"],
            location=m["location"],
            at=m["at"].replace("Z", "+00:00"),
        )
        for m in events
    ]


def evidence(*, status="SHIPPED", tracking=True, fisher=False):
    # The simulator keeps its original plan alongside ACT events. GTOT at
    # the loading port releases EMPTY equipment, not the buyer's delivery.
    events = [
        event("GTOT", "ACT", POL, "2026-11-08T11:53:00Z"),
        event("LOAD", "ACT", POL, "2026-11-12T23:53:00Z"),
        event("DEPA", "PLN", POL, "2026-11-13T11:53:00Z"),
        event("DEPA", "ACT", POL, "2026-11-13T11:53:00Z"),
        event("ARRI", "PLN", POD, "2026-12-15T11:53:00Z"),
        event("GTOT", "PLN", POD, "2026-12-18T11:53:00Z"),
    ]
    if status in ("ARRIVED", "DELIVERED"):
        events.append(event("ARRI", "ACT", POD, "2026-12-15T12:00:00Z"))
    if status == "DELIVERED":
        events.append(event("GTOT", "ACT", POD, "2026-12-18T12:00:00Z"))
    order = dict(
        po_no="FI-1007" if fisher else REF,
        matched=True,
        status=status,
        versioned=True,
        milestones=events,
    )
    shipment = dict(
        status=status,
        pol=POL,
        pod=POD,
        eta="2026-12-15",
        events=project(events),
    )
    return dict(order=order, tracking=shipment if tracking else None)


class OrderFacts(unittest.TestCase):
    def held(self, facts, ref=REF, *, arrival=True):
        text, why = oc.choose_shipping(facts, ref, arrival=arrival)
        self.assertEqual(text, "")
        self.assertIn(why, {"erp_missing", "erp_mismatch", "erp_conflict", "erp_unsupported"})

    def test_dispatch_and_forecast_are_separate_facts(self):
        for linked in (False, True):
            data = evidence(tracking=linked)
            for arrival, text in ((False, SENT), (True, WAITING)):
                with self.subTest(linked=linked, arrival=arrival):
                    self.assertEqual(
                        oc.choose_shipping(data, REF, arrival=arrival), (text, "shipping_summary")
                    )

    def test_no_draft_or_customer_field_can_supply_a_status(self):
        data = evidence()
        data.update(draft="Order was cancelled.", status="DELIVERED")
        data["order"]["customer"] = "External customer"
        self.assertEqual(oc.choose_shipping(data, REF, arrival=True), (WAITING, "shipping_summary"))
        self.held(dict(draft=SENT, status="SHIPPED", tracking=data["tracking"]))

    def test_missing_forecast_never_generates_an_eta_statement(self):
        for linked in (False, True):
            data = evidence(tracking=linked)
            events = data["order"]["milestones"]
            events[:] = [m for m in events if m["code"] != "ARRI"]
            if linked:
                data["tracking"].update(events=project(events), eta=None)
            self.held(data)
            self.assertEqual(
                oc.choose_shipping(data, REF, arrival=False), (SENT, "shipping_summary")
            )

    def test_only_actual_departure_confirms_shipment(self):
        for change in (dict(classifier="EST"), dict(at="2026-11-13"), dict(location="")):
            data = evidence(tracking=False)
            data["order"]["milestones"][3].update(change)
            self.held(data, arrival=False)
            self.held(data)

    def test_malformed_or_mismatched_facts_fail_closed(self):
        for data in (None, [], {}, {"order": []}, {"order": "SHIPPED"}):
            self.held(data)
        for change in (
            dict(po_no="FI-1007"),
            dict(matched=False),
            dict(matched=1),
            dict(status="ON_HOLD"),
            dict(status="CANCELLED"),
            dict(status=["SHIPPED"]),
            dict(versioned=False),
            dict(versioned=1),
            dict(milestones=[None]),
            dict(milestones={}),
        ):
            data = evidence()
            data["order"].update(change)
            self.held(data)
        self.held(evidence(), ref="OTHER-99")
        self.held(evidence(), ref="FI-1007")

    def test_malformed_json_cannot_raise_or_supply_evidence(self):
        for bad in ([], {}, None, True, 2):
            for key in ("pol", "pod", "status", "events", "eta"):
                data = evidence()
                data["tracking"][key] = bad
                self.held(data)
            for key in ("code", "at", "classifier", "location"):
                data = evidence(tracking=False)
                data["order"]["milestones"][3][key] = bad
                self.held(data)
        data = evidence(tracking=False)
        data["order"]["milestones"][3]["at"] = "0001-01-01T00:00:00+01:00"
        self.held(data)

    def test_tracking_must_match_the_order_and_dates(self):
        for change in (
            dict(status="ARRIVED"),
            dict(pol="CNSHA"),
            dict(pod="DKAAR"),
            dict(eta="2026-12-16"),
            dict(eta="yesterday"),
            dict(events=[]),
            dict(events=[{}]),
        ):
            data = evidence()
            data["tracking"].update(change)
            self.held(data)
        for change in (
            dict(eventType="EQUIPMENT"),
            dict(at="2026-12-15T12:00:01Z"),
            dict(classifier="ACT"),
            dict(location="OTHER"),
        ):
            data = evidence()
            data["tracking"]["events"][4].update(change)
            self.held(data)

    def test_estimate_can_supersede_the_plan_but_is_never_promised(self):
        data = evidence()
        events = data["order"]["milestones"]
        events.append(event("ARRI", "EST", POD, "2026-12-17T12:30:00Z"))
        data["tracking"].update(events=project(events), eta="2026-12-17")
        self.assertEqual(oc.choose_shipping(data, REF, arrival=True), (WAITING, "shipping_summary"))
        data["tracking"]["eta"] = "2026-12-15"
        self.held(data)

    def test_real_arrival_and_delivery_require_distinct_events(self):
        for linked in (False, True):
            for status, ref, text in (
                ("ARRIVED", REF, "Your sample order RO-1013 has arrived at the destination port."),
                ("DELIVERED", "FI-1007", "Your sample order FI-1007 has been delivered."),
            ):
                data = evidence(status=status, tracking=linked, fisher=ref == "FI-1007")
                self.assertEqual(
                    oc.choose_shipping(data, ref, arrival=True), (text, "shipping_summary")
                )
                data["order"]["milestones"].pop()
                self.held(data, ref)

    def test_conflicting_status_and_timeline_must_not_be_summarized(self):
        for extra in (
            event("DEPA", "ACT", POD, "2026-12-16T12:00:00Z"),
            event("ARRI", "ACT", POD, "2026-12-15T12:00:00Z"),
            event("GTOT", "ACT", POD, "2026-12-18T12:00:00Z"),
        ):
            data = evidence(tracking=False)
            data["order"]["milestones"].append(extra)
            self.held(data)
        data = evidence(status="DELIVERED", tracking=False)
        data["order"]["milestones"][-1]["at"] = "2026-12-12T12:00:00Z"
        self.held(data)
