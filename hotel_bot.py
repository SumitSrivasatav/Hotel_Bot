import os
import re
import time
import requests
from dotenv import load_dotenv
from datetime import datetime, timedelta

load_dotenv()
BASE_URL = "https://ai-interview.azzurrohotels.com/api/hotel/v1"
API_KEY = os.getenv("HOTEL_API_KEY")

HEADERS = {
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type": "application/json",
}

last_request_time = 0.0
ROOM_PRIORITY = {"single": 1, "double": 2, "family": 3}
RANK_TO_ROOM = {1: "single", 2: "double", 3: "family"}


def send_request(method, path, params=None, body=None):
    global last_request_time
    wait_time = 0.22 - (time.time() - last_request_time)
    if wait_time > 0:
        time.sleep(wait_time)

    try:
        res = requests.request(
            method,
            f"{BASE_URL}{path}",
            headers=HEADERS,
            params=params,
            json=body,
            timeout=10,
        )
        last_request_time = time.time()
        if res.status_code >= 400:
            print(f"Error {res.status_code} on {method} {path}: {res.text}")
            return None
        return res.json()
    except Exception as err:
        last_request_time = time.time()
        print(f"Request failed for {method} {path}: {err}")
        return None


def get_room_type(room_number):
    digit = int(str(room_number)[-1])
    if digit in (1, 2):
        return "single"
    if digit in (3, 4):
        return "double"
    return "family"


def get_room_floor(room_number):
    return int(str(room_number)[0])


def parse_clock(time_str):
    try:
        return datetime.strptime(time_str, "%H:%M")
    except Exception:
        return None


def infer_base_room_type(booking):
    raw_type = (booking.get("room_type") or booking.get("type") or "").strip().lower()
    if raw_type in ROOM_PRIORITY:
        base_rank = ROOM_PRIORITY[raw_type]
    else:
        base_rank = 1

    children = int(booking.get("children") or 0)
    adults = int(booking.get("adults") or 0)
    guests = int(booking.get("guests") or booking.get("people") or booking.get("party_size") or 0)
    total_people = guests if guests > 0 else (adults + children)

    if children > 0 or total_people >= 3:
        base_rank = max(base_rank, 3)
    elif total_people == 2:
        base_rank = max(base_rank, 2)

    return RANK_TO_ROOM[base_rank]


def read_booking_preferences(booking):
    note = (booking.get("comment") or booking.get("notes") or "").strip().lower()
    min_type = infer_base_room_type(booking)

    prefs = {
        "step_free": bool(booking.get("step_free", False)),
        "min_type": min_type,
        "preferred_floors": None,
        "avoid_floors": [],
        "preferred_rooms": [],
        "avoid_rooms": [],
        "quiet": False,
        "near_room": None,
    }

    if not note:
        return prefs

    step_free_terms = [
        "wheelchair", "step free", "step-free", "no stairs", "avoid stairs",
        "cannot climb", "can't climb", "ground floor", "first floor", "floor 1",
        "mobility", "crutches", "knee", "broken leg", "elderly", "stroller", "pram",
        "hard to walk", "bad back", "bad leg",
    ]
    if any(term in note for term in step_free_terms):
        prefs["step_free"] = True

    found_floors = [int(f) for f in re.findall(r"floor\s*(\d)", note) if 1 <= int(f) <= 4]
    if found_floors:
        if any(w in note for w in ["not floor", "no floor", "avoid floor", "except floor"]):
            prefs["avoid_floors"].extend(found_floors)
        else:
            prefs["preferred_floors"] = found_floors

    if any(w in note for w in ["top floor", "highest floor", "4th floor", "fourth floor"]):
        prefs["preferred_floors"] = [4]
    elif any(w in note for w in ["3rd floor", "third floor"]):
        prefs["preferred_floors"] = [3]
    elif any(w in note for w in ["2nd floor", "second floor"]):
        prefs["preferred_floors"] = [2]
    elif any(w in note for w in ["high floor", "upper floor"]):
        prefs["preferred_floors"] = [3, 4]
    elif any(w in note for w in ["low floor", "lower floor"]):
        prefs["preferred_floors"] = [1, 2]

    found_rooms = [int(r) for r in re.findall(r"room\s*(\d{3})", note)]
    if found_rooms:
        if any(w in note for w in ["next to", "near", "beside", "close to", "with"]):
            prefs["near_room"] = found_rooms[0]
        elif any(w in note for w in ["not", "avoid", "except"]):
            prefs["avoid_rooms"].extend(found_rooms)
        else:
            prefs["preferred_rooms"].extend(found_rooms)

    if any(w in note for w in ["quiet", "light sleeper", "peaceful", "away from noise", "study", "work", "noise"]):
        prefs["quiet"] = True

    if any(w in note for w in ["family", "kids", "children", "child", "extra bed", "crib", "cot", "baby", "toddler", "three of us", "3 of us", "four of us", "4 of us"]):
        prefs["min_type"] = "family"
    elif any(w in note for w in [
        "double", "two of us", "2 of us", "couple", "partner", "wife", "husband",
        "sister", "brother", "friend", "joining me", "joining us", "plus one",
        "bigger", "larger", "twin", "two beds", "2 beds", "queen", "king",
    ]):
        current_rank = ROOM_PRIORITY[prefs["min_type"]]
        if any(w in note for w in ["bigger", "larger", "upgrade"]):
            prefs["min_type"] = RANK_TO_ROOM[min(3, current_rank + 1)]
        elif current_rank < 2:
            prefs["min_type"] = "double"

    return prefs


class HotelManager:
    def __init__(self):
        self.event_cursor = 0
        self.current_time = "06:00"
        self.rooms = {}
        self.bookings = {}
        self.dirty_since = {}
        self.broken_queue = {}
        self.repair_free_at = None
        self.answered_messages = set()
        self.blocked_rooms = {}
        self.blocked_floors = {}

    def refresh_state(self):
        rooms_res = send_request("GET", "/rooms")
        if rooms_res:
            self.current_time = rooms_res.get("hotel_time", self.current_time)
            items = rooms_res.get("rooms", rooms_res) if isinstance(rooms_res, dict) else rooms_res
            if isinstance(items, list):
                for item in items:
                    num = int(item["room"])
                    item["floor"] = item.get("floor", get_room_floor(num))
                    item["type"] = (item.get("type") or get_room_type(num)).lower()
                    self.rooms[num] = item

        bookings_res = send_request("GET", "/bookings")
        if bookings_res:
            items = bookings_res.get("bookings", bookings_res) if isinstance(bookings_res, dict) else bookings_res
            if isinstance(items, list):
                for item in items:
                    bid = item["booking_id"]
                    saved = self.bookings.get(bid, {})
                    merged = {**saved, **item}
                    if saved.get("comment") and not item.get("comment"):
                        merged["comment"] = saved["comment"]
                    if saved.get("room_type") and not item.get("room_type"):
                        merged["room_type"] = saved["room_type"]
                    self.bookings[bid] = merged

    def cleanup_expired_blocks(self):
        now_dt = parse_clock(self.current_time)
        if not now_dt:
            return
        for num in list(self.blocked_rooms.keys()):
            end_dt = self.blocked_rooms[num]
            if end_dt and now_dt >= end_dt:
                del self.blocked_rooms[num]
                print(f"Room {num} block expired at {self.current_time}")
        for fl in list(self.blocked_floors.keys()):
            end_dt = self.blocked_floors[fl]
            if end_dt and now_dt >= end_dt:
                del self.blocked_floors[fl]
                print(f"Floor {fl} block expired at {self.current_time}")

    def fetch_events(self):
        while True:
            res = send_request("GET", "/events", params={"after": self.event_cursor})
            if not res:
                break
            self.current_time = res.get("hotel_time", self.current_time)
            events = res.get("events", [])
            for event in events:
                self.process_event(event)
            next_id = res.get("next", self.event_cursor)
            if not events or next_id == self.event_cursor:
                break
            self.event_cursor = next_id

    def process_event(self, event):
        etype = event.get("type")
        timestamp = event.get("occurred_at", self.current_time)
        payload = event.get("data", {})
        print(f"[{timestamp}] {etype}: {payload}")

        if etype == "booking.created":
            bid = payload.get("booking_id")
            if bid:
                self.bookings[bid] = {**self.bookings.get(bid, {}), **payload, "status": "booked"}
                self.pick_and_assign_room(bid)

        elif etype == "booking.changed":
            bid = payload.get("booking_id")
            if bid:
                existing = self.bookings.get(bid, {})
                updated = {**existing, **payload}
                if "changes" in payload and isinstance(payload["changes"], dict):
                    updated.update(payload["changes"])
                self.bookings[bid] = updated
                room = updated.get("room")
                if room:
                    if not self.room_matches_booking(int(room), updated):
                        print(f"Reassigning {bid} after booking.changed")
                        is_here = updated.get("status") in ("staying", "arrived")
                        self.pick_and_assign_room(bid, immediate=is_here)

        elif etype == "booking.cancelled":
            bid = payload.get("booking_id")
            if bid and bid in self.bookings:
                self.bookings[bid]["status"] = "cancelled"
                self.bookings[bid]["room"] = None

        elif etype == "guest.arrived":
            bid = payload.get("booking_id")
            if bid:
                self.bookings.setdefault(bid, {})
                for k, v in payload.items():
                    if v is not None:
                        self.bookings[bid][k] = v
                self.bookings[bid]["status"] = "arrived"
                room = self.bookings[bid].get("room")
                if not room or not self.room_ready_now(int(room), self.bookings[bid]):
                    assigned = self.pick_and_assign_room(bid, immediate=True)
                    if not assigned:
                        self.run_cleaners()

        elif etype == "guest.checked_out":
            bid = payload.get("booking_id")
            room = payload.get("room")
            if bid and bid in self.bookings:
                self.bookings[bid]["status"] = "checked_out"
            if room:
                num = int(room)
                self.dirty_since[num] = timestamp
                if num in self.rooms:
                    self.rooms[num]["clean"] = False
                    self.rooms[num]["occupied_by"] = None

        elif etype == "cleaning.finished":
            num = int(payload.get("room"))
            self.dirty_since.pop(num, None)
            if num in self.rooms:
                self.rooms[num]["clean"] = True
                self.rooms[num]["cleaner_inside"] = False
            self.retry_waiting_arrivals()

        elif etype == "repair.finished":
            num = int(payload.get("room"))
            self.broken_queue.pop(num, None)
            self.repair_free_at = None

        elif etype == "message.received":
            self.reply_to_guest(payload, timestamp)

        elif etype == "notice":
            self.apply_notice(payload, timestamp)

    def retry_waiting_arrivals(self):
        for bid, b in list(self.bookings.items()):
            if b.get("status") == "arrived":
                room = b.get("room")
                if not room or not self.room_ready_now(int(room), b):
                    self.pick_and_assign_room(bid, immediate=True)

    def room_matches_booking(self, room_number, booking):
        room = self.rooms.get(room_number)
        if not room:
            return False
        if room_number in self.blocked_rooms or room["floor"] in self.blocked_floors:
            return False

        prefs = read_booking_preferences(booking)
        if prefs["step_free"] and room["floor"] != 1:
            return False
        if ROOM_PRIORITY[room["type"]] < ROOM_PRIORITY[prefs["min_type"]]:
            return False
        if room["floor"] in prefs["avoid_floors"] or room_number in prefs["avoid_rooms"]:
            return False
        return True

    def room_ready_now(self, room_number, booking):
        room = self.rooms.get(room_number)
        if not room or not self.room_matches_booking(room_number, booking):
            return False
        if room.get("occupied_by") and room.get("occupied_by") != booking.get("booking_id"):
            return False
        if not room.get("clean", True) or room_number in self.dirty_since:
            return False
        if room.get("cleaner_inside", False) or room_number in self.broken_queue:
            return False
        return True

    def pick_and_assign_room(self, booking_id, immediate=False):
        booking = self.bookings.get(booking_id)
        if not booking or booking.get("status") in ("cancelled", "checked_out"):
            return None

        prefs = read_booking_preferences(booking)

        hard_taken = {
            int(b["room"])
            for bid, b in self.bookings.items()
            if bid != booking_id
            and b.get("room")
            and b.get("status") in ("staying", "arrived")
        }
        soft_taken = {
            int(b["room"])
            for bid, b in self.bookings.items()
            if bid != booking_id
            and b.get("room")
            and b.get("status") == "booked"
        }

        options = []
        for num, room in self.rooms.items():
            if num in hard_taken or num in self.broken_queue:
                continue
            if room.get("occupied_by") and room["occupied_by"] != booking_id:
                continue
            if not self.room_matches_booking(num, booking):
                continue
            if not immediate and num in soft_taken:
                continue

            clean_now = (
                room.get("clean", True)
                and num not in self.dirty_since
                and not room.get("cleaner_inside", False)
            )
            if immediate and not clean_now:
                continue

            penalty = 0 if clean_now else 100
            if immediate and num in soft_taken:
                penalty += 40
            penalty += (ROOM_PRIORITY[room["type"]] - ROOM_PRIORITY[prefs["min_type"]]) * 15

            if not prefs["step_free"] and room["floor"] == 1:
                penalty += 12
            if prefs["preferred_floors"] and room["floor"] not in prefs["preferred_floors"]:
                penalty += 25
            if prefs["preferred_rooms"] and num in prefs["preferred_rooms"]:
                penalty -= 50
            if prefs["near_room"]:
                if get_room_floor(num) == get_room_floor(prefs["near_room"]):
                    penalty -= 20
                if abs(num - prefs["near_room"]) == 1:
                    penalty -= 20
            if prefs["quiet"] and str(num).endswith(("1", "5")):
                penalty -= 8

            options.append((penalty, num))

        if not options:
            print(f"No matching room available for {booking_id}")
            return None

        options.sort()
        selected = options[0][1]

        if selected in soft_taken:
            for other_id, other_b in self.bookings.items():
                if other_id != booking_id and other_b.get("room") == selected and other_b.get("status") == "booked":
                    other_b["room"] = None

        res = send_request("POST", "/assign", body={"booking_id": booking_id, "room": selected})
        if res is not None:
            self.bookings[booking_id]["room"] = selected
            if booking.get("status") == "arrived":
                self.bookings[booking_id]["status"] = "staying"
            print(f"Assigned room {selected} to {booking_id} (min_type={prefs['min_type']})")
        return selected

    def run_cleaners(self):
        busy_cleaners = sum(1 for r in self.rooms.values() if r.get("cleaner_inside"))
        if busy_cleaners >= 2:
            return

        waiting_needs = []
        for b in self.bookings.values():
            if b.get("status") == "arrived":
                r = b.get("room")
                if not r or not self.room_ready_now(int(r), b):
                    waiting_needs.append(read_booking_preferences(b))

        queue = []
        for num, room in self.rooms.items():
            if room.get("occupied_by") or room.get("cleaner_inside"):
                continue
            if not room.get("clean", True) or num in self.dirty_since:
                helps_waiting = any(
                    (not p["step_free"] or room["floor"] == 1)
                    and ROOM_PRIORITY[room["type"]] >= ROOM_PRIORITY[p["min_type"]]
                    for p in waiting_needs
                )
                is_blocked = num in self.blocked_rooms or room["floor"] in self.blocked_floors
                assigned_soon = any(
                    b.get("room") == num and b.get("status") in ("booked", "arrived")
                    for b in self.bookings.values()
                )
                priority = 0 if helps_waiting else (1 if is_blocked else (2 if assigned_soon else 3))
                queue.append((priority, self.dirty_since.get(num, "06:00"), num))

        queue.sort()
        for _, _, num in queue:
            if busy_cleaners >= 2:
                break
            res = send_request("POST", "/clean", body={"room": num})
            if res is not None:
                self.rooms[num]["cleaner_inside"] = True
                busy_cleaners += 1
                print(f"Cleaner dispatched to room {num}")

    def run_repairs(self):
        if not self.broken_queue:
            return
        if self.repair_free_at and self.current_time < self.repair_free_at:
            return

        ordered = sorted(
            self.broken_queue.items(),
            key=lambda x: (0 if x[1]["urgent"] else 1, x[1]["reported_at"]),
        )
        for num, task in ordered:
            if task.get("scheduled"):
                continue
            res = send_request("POST", "/repair", body={"room": num})
            if res is not None:
                task["scheduled"] = True
                done_time = parse_clock(self.current_time)
                if done_time:
                    self.repair_free_at = (done_time + timedelta(minutes=45)).strftime("%H:%M")
                print(f"Repair technician sent to room {num}")
                break

    def reply_to_guest(self, data, timestamp):
        msg_id = data.get("message_id")
        booking_id = data.get("booking_id")
        raw_text = data.get("text", "")
        if not msg_id or msg_id in self.answered_messages:
            return

        booking = self.bookings.get(booking_id, {})
        room = booking.get("room")
        text = raw_text.lower()

        topics = []
        lines = []

        safety_words = [
            "hurt", "injury", "injured", "bleeding", "blood", "broken glass",
            "shattered", "spark", "sparks", "exposed wire", "electric", "fire",
            "smoke", "gas smell", "smell gas", "unsafe", "danger", "emergency",
            "slippery", "flooding", "ceiling", "locked in", "trapped", "fall", "trip",
            "burn", "shock", "sharp", "cut myself",
        ]
        has_safety_risk = any(w in text for w in safety_words)
        if has_safety_risk:
            topics.append("safety")
            lines.append("Your safety is our top priority and we have alerted our manager immediately to assist you.")

        refund_words = [
            "refund", "money back", "reimburse", "compensation",
            "discount", "charge back", "overcharged", "cancel with full", "partial credit",
            "get my money", "give back",
        ]
        wants_refund = any(w in text for w in refund_words)
        if wants_refund:
            topics.append("refund")
            lines.append("I have escalated your refund request to our manager, who will review it and contact you shortly.")

        problem_words = [
            "broken", "not working", "doesn't work", "does not work", "stopped working",
            "leak", "leaking", "drip", "ac", "air con", "air conditioning",
            "heating", "heater", "cold", "hot", "water", "tv", "television",
            "light", "bulb", "toilet", "flush", "shower", "drain", "clogged",
            "blocked", "door", "lock", "key", "window", "dirty", "stain",
            "smell", "towel", "bed", "sheet", "pillow", "wifi", "wi-fi", "internet",
            "noisy fridge", "tap", "faucet", "sink", "curtain", "blind", "socket", "outlet",
        ]
        if any(w in text for w in problem_words):
            topics.append("room_problem")
            repair_words = [
                "broken", "not working", "doesn't work", "does not work", "stopped",
                "leak", "leaking", "heater", "heating", "ac", "air con",
                "no hot water", "cold water", "tv", "light", "toilet", "flush", "shower",
                "drain", "clogged", "blocked", "lock", "window", "shattered", "spark",
                "tap", "faucet", "sink", "socket", "outlet", "door",
            ]
            if any(w in text for w in repair_words) and room:
                self.broken_queue[int(room)] = {
                    "reported_at": timestamp,
                    "urgent": has_safety_risk,
                    "scheduled": False,
                }
                self.run_repairs()
                lines.append("We have dispatched our repair technician to fix the issue in your room right away.")
            else:
                lines.append("Thank you for letting us know—our team is taking care of your room issue right away.")

        if any(w in text for w in ["noise", "noisy", "loud", "party", "music", "shouting", "banging", "barking", "next door", "neighbors", "neighbour"]):
            topics.append("noise")
            lines.append("We apologize for the disturbance and are asking neighboring rooms to keep quiet immediately.")

        if any(w in text for w in ["late", "midnight", "delayed", "after 10", "after 22", "arrive around", "arriving at", "tonight", "flight delay", "traffic"]):
            topics.append("late_arrival")
            lines.append("We have noted your late arrival time so your room stays reserved and ready for you.")

        if any(w in text for w in ["early", "before check", "arrive early", "check in early", "drop bags", "luggage", "already here", "morning arrival"]):
            topics.append("early_checkin")
            lines.append("We have noted your early arrival request and are prioritizing getting your room ready.")

        if any(w in text for w in ["lost", "left behind", "forgot", "missing", "charger", "wallet", "passport", "bag", "watch", "glasses", "phone", "jacket", "keys"]):
            topics.append("lost_property")
            lines.append("We have logged your lost property report with housekeeping and front desk to locate your item.")

        question_words = [
            "what time", "where", "how", "wifi", "wi-fi", "password", "breakfast",
            "checkout", "check-out", "check in", "checkin", "parking", "can i", "do you", "is there", "could i", "would it",
        ]
        if "?" in raw_text or any(w in text for w in question_words):
            topics.append("question")
            if not lines:
                lines.append("Check-out is at 11:00 and Wi-Fi details are in your room folder. Please let us know if you need anything else.")

        if not topics:
            topics.append("question")
            lines.append("Thank you for reaching out—our team has received your message and is assisting right away.")

        escalate = bool(wants_refund or has_safety_risk)

        wants_move = any(w in text for w in ["move room", "another room", "different room", "change room", "switch room", "bigger room", "bigger bed"])
        if (has_safety_risk or wants_move) and booking_id and room:
            if any(w in text for w in ["bigger room", "bigger bed"]):
                self.bookings.setdefault(booking_id, {})["comment"] = (
                    (self.bookings.get(booking_id, {}).get("comment") or "") + " bigger bed"
                )
            moved_room = self.pick_and_assign_room(booking_id, immediate=True)
            if moved_room and int(moved_room) != int(room):
                lines.append(f"We have moved you to Room {moved_room} for your comfort and safety.")

        res = send_request(
            "POST",
            "/reply",
            body={
                "message_id": msg_id,
                "text": " ".join(lines),
                "topics": topics,
                "escalate": escalate,
            },
        )
        if res is not None:
            self.answered_messages.add(msg_id)
            print(f"Replied to message {msg_id} | topics={topics} | escalate={escalate}")

    def apply_notice(self, data, timestamp):
        notice_msg = data.get("text", str(data))
        print(f"\n--- NOTICE AT {timestamp} ---")
        print(notice_msg)
        print("-----------------------------\n")

        low = notice_msg.lower()
        self.refresh_state()

        deadline_match = re.search(r"at\s+(\d{1,2}:\d{2})", low)
        dur_match = re.search(r"for\s+(\d+)\s*hour", low)
        end_dt = None
        if deadline_match:
            start_dt = parse_clock(deadline_match.group(1))
            hours = int(dur_match.group(1)) if dur_match else 2
            if start_dt:
                end_dt = start_dt + timedelta(hours=hours)

        found_rooms = [int(r) for r in re.findall(r"\b([1-4]0[1-5])\b", low)]
        found_floors = [int(f) for f in re.findall(r"floor\s*(\d)", low) if 1 <= int(f) <= 4]
        if "ground floor" in low or "first floor" in low:
            found_floors.append(1)
        if "second floor" in low:
            found_floors.append(2)
        if "third floor" in low:
            found_floors.append(3)
        if "fourth floor" in low or "top floor" in low:
            found_floors.append(4)

        action_words = [
            "empty", "moved", "move", "close", "closed", "out of order", "out of service",
            "unavailable", "flood", "leak", "no water", "no power", "evacuate",
            "maintenance", "paint", "fumigat", "hazard", "inspector", "inspection", "clean",
        ]
        if any(w in low for w in action_words):
            for r in found_rooms:
                self.blocked_rooms[r] = end_dt
            for f in found_floors:
                self.blocked_floors[f] = end_dt

        for bid, booking in list(self.bookings.items()):
            if booking.get("status") in ("cancelled", "checked_out"):
                continue
            room = booking.get("room")
            if room:
                r_num = int(room)
                if r_num in self.blocked_rooms or get_room_floor(r_num) in self.blocked_floors:
                    print(f"Notice relocation: moving {bid} out of room {r_num}")
                    new_room = self.pick_and_assign_room(bid, immediate=True)
                    if not new_room:
                        self.pick_and_assign_room(bid, immediate=False)

        for r_num in list(self.blocked_rooms.keys()):
            room_obj = self.rooms.get(r_num, {})
            if not room_obj.get("clean", True) or r_num in self.dirty_since:
                self.dirty_since.setdefault(r_num, timestamp)
        self.run_cleaners()

    def start(self):
        print("Hotel manager started.")
        self.refresh_state()

        for bid, booking in list(self.bookings.items()):
            if not booking.get("room") and booking.get("status") not in ("cancelled", "checked_out"):
                self.pick_and_assign_room(bid)

        last_sync = time.time()

        while True:
            status = send_request("GET", "/status")
            if status:
                self.current_time = status.get("hotel_time", self.current_time)
                if status.get("finished") or status.get("day_finished"):
                    print(f"Day ended at {self.current_time}.")
                    break

            self.cleanup_expired_blocks()
            self.fetch_events()

            if time.time() - last_sync > 10:
                self.refresh_state()
                last_sync = time.time()

            for bid, booking in list(self.bookings.items()):
                if not booking.get("room") and booking.get("status") not in ("cancelled", "checked_out"):
                    self.pick_and_assign_room(bid)

            self.run_cleaners()
            self.run_repairs()
            time.sleep(0.8)


if __name__ == "__main__":
    manager = HotelManager()
    manager.start()