from datetime import datetime

from callpipe.booking import MeetingRequest, choose_slot


def t(text):
    return datetime.fromisoformat(f"2026-{text}:00+03:00")


def slot(start, available=True):
    hour = int(start[-5:-3])
    return {"start": f"2026-{start}:00+03:00", "end": f"2026-{start[:-5]}{hour + 1:02d}:00:00+03:00", "available": available}


CALENDAR = [
    slot("11-03T14:00"), slot("11-03T15:00"), slot("11-03T16:00", available=False),
    slot("11-03T17:00"), slot("11-04T10:00"),
]
CALL = t("10-30T11:00")


def start_of(chosen):
    return chosen["start"][5:16]


def test_free_requested_slot_is_booked():
    assert start_of(choose_slot(CALENDAR, MeetingRequest(requested_start=t("11-03T15:00")), CALL)) == "11-03T15:00"


def test_taken_slot_moves_to_the_earliest_after_it():
    assert start_of(choose_slot(CALENDAR, MeetingRequest(requested_start=t("11-03T16:00")), CALL)) == "11-03T17:00"


def test_taken_slot_can_roll_to_the_next_day():
    calendar = [slot("11-03T16:00", available=False), slot("11-04T10:00")]
    assert start_of(choose_slot(calendar, MeetingRequest(requested_start=t("11-03T16:00")), CALL)) == "11-04T10:00"


def test_never_books_before_the_requested_time():
    calendar = [slot("11-03T14:00"), slot("11-03T15:00", available=False)]
    assert choose_slot(calendar, MeetingRequest(requested_start=t("11-03T15:00")), CALL) is None


def test_vague_request_gets_the_earliest_slot_that_matches():
    request = MeetingRequest(window_start=t("11-03T12:00"), window_end=t("11-03T18:00"))
    assert start_of(choose_slot(CALENDAR, request, CALL)) == "11-03T14:00"


def test_vague_request_with_nothing_matching_is_none_not_something_else():
    request = MeetingRequest(window_start=t("11-03T16:00"), window_end=t("11-03T17:00"))
    assert choose_slot(CALENDAR, request, CALL) is None


def test_slot_must_fit_inside_the_window():
    request = MeetingRequest(window_start=t("11-03T14:30"), window_end=t("11-03T16:00"))
    assert start_of(choose_slot(CALENDAR, request, CALL)) == "11-03T15:00"


def test_slots_in_the_past_of_the_call_are_never_booked():
    """The call's own time is the reference, not the wall clock."""
    calendar = [slot("10-30T10:00"), slot("10-30T14:00")]
    assert start_of(choose_slot(calendar, MeetingRequest(), CALL)) == "10-30T14:00"


def test_excluded_slots_are_skipped():
    request = MeetingRequest(requested_start=t("11-03T15:00"))
    assert start_of(choose_slot(CALENDAR, request, CALL, excluded={slot("11-03T15:00")["start"]})) == "11-03T17:00"


def test_unsorted_calendar_still_gives_the_earliest():
    assert start_of(choose_slot(list(reversed(CALENDAR)), MeetingRequest(), CALL)) == "11-03T14:00"
