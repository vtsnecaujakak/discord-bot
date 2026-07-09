import discord
from discord.ext import commands, tasks
import json
import os
import requests
import random
import time
import asyncio
import threading
import websockets
import aiohttp
from typing import Optional
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict
import re
import base64
from dotenv import load_dotenv

load_dotenv()

HANOI_TZ = timezone(timedelta(hours=7))
API_BASE = "https://discord.com/api/v9"
SUPPORTED_TASKS = [
    "WATCH_VIDEO",
    "PLAY_ON_DESKTOP",
    "STREAM_ON_DESKTOP",
    "PLAY_ACTIVITY",
    "WATCH_VIDEO_ON_MOBILE",
]

bot_status = defaultdict(dict)
bot_lock = threading.Lock()
anti_data_file = "anti.json"
spam_sessions = {}

def get_config():
    return {
        "TOKEN": os.getenv("DISCORD_TOKEN"),
        "ID_ADM": int(os.getenv("ID_ADM", "0")),
        "ID_PHU_ADM": int(os.getenv("ID_PHU_ADM", "0")),
        "ID_CHANNEL_LOG_BOT": int(os.getenv("ID_CHANNEL_LOG_BOT", "0")),
        "ID_CHANNEL_LOG_ANTIRAID": int(os.getenv("ID_CHANNEL_LOG_ANTIRAID", "0")),
        "ID_CHANNEL_LOG_ANTINUKE": int(os.getenv("ID_CHANNEL_LOG_ANTINUKE", "0")),
        "ID_ROLE_MEMBER": int(os.getenv("ID_ROLE_MEMBER", "0")),
        "ID_CHANNEL_RESULT": int(os.getenv("ID_CHANNEL_RESULT", "0")),
    }

CONFIG = get_config()

def get_hanoi_time():
    return datetime.now(HANOI_TZ)

def fetch_latest_build_number() -> int:
    FALLBACK = 504649
    try:
        ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
        r = requests.get("https://discord.com/app", headers={"User-Agent": ua}, timeout=15)
        if r.status_code != 200: 
            return FALLBACK

        scripts = re.findall(r'/assets/([a-f0-9]+)\.js', r.text)
        if not scripts:
            scripts_alt = re.findall(r'src="(/assets/[^"]+\.js)"', r.text)
            scripts = [s.split('/')[-1].replace('.js', '') for s in scripts_alt]

        for asset_hash in scripts[-5:]:
            try:
                ar = requests.get(f"https://discord.com/assets/{asset_hash}.js", headers={"User-Agent": ua}, timeout=15)
                m = re.search(r'buildNumber["\s:]+["\s]*(\d{5,7})', ar.text)
                if m: 
                    return int(m.group(1))
            except Exception: 
                continue
        return FALLBACK
    except Exception: 
        return FALLBACK

def make_super_properties(build_number: int) -> str:
    obj = {
        "os": "Windows", "browser": "Discord Client", "release_channel": "stable",
        "client_version": "1.0.9175", "os_version": "10.0.26100", "os_arch": "x64",
        "app_arch": "x64", "system_locale": "en-US",
        "browser_user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) discord/1.0.9175 Chrome/128.0.6613.186 Electron/32.2.7 Safari/537.36",
        "browser_version": "32.2.7", "client_build_number": build_number,
        "native_build_number": 59498, "client_event_source": None,
    }
    return base64.b64encode(json.dumps(obj).encode()).decode()

class DiscordQuestAPI:
    def __init__(self, token: str, build_number: int):
        self.token = token
        self.session = requests.Session()
        self.username = "Unknown"
        self.user_id = "Unknown"
        ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) discord/1.0.9175 Chrome/128.0.6613.186 Electron/32.2.7 Safari/537.36"
        self.session.headers.update({
            "Authorization": token, "Content-Type": "application/json",
            "User-Agent": ua, "X-Super-Properties": make_super_properties(build_number),
            "X-Discord-Locale": "en-US", "X-Discord-Timezone": "Asia/Ho_Chi_Minh",
        })

    def get(self, path: str, **kwargs): 
        return self.session.get(f"{API_BASE}{path}", **kwargs)
    
    def post(self, path: str, payload: Optional[dict] = None, **kwargs): 
        return self.session.post(f"{API_BASE}{path}", json=payload, **kwargs)

    def validate_token(self) -> bool:
        try:
            r = self.get("/users/@me")
            if r.status_code == 200:
                user = r.json()
                self.username = user.get("username", "?")
                self.user_id = user.get("id", "?")
                return True
            return False
        except Exception: 
            return False

def _get(d: Optional[dict], *keys):
    if d is None: 
        return None
    for k in keys:
        if k in d: 
            return d[k]
    return None

def get_task_config(quest: dict) -> Optional[dict]:
    return _get(quest.get("config", {}), "taskConfig", "task_config", "taskConfigV2", "task_config_v2")

def get_quest_name(quest: dict) -> str:
    cfg = quest.get("config", {})
    msgs = cfg.get("messages", {})
    name = _get(msgs, "questName", "quest_name") or _get(msgs, "gameTitle", "game_title") or cfg.get("application", {}).get("name")
    return name.strip() if name else f"Quest{quest.get('id', '?')}"

def get_quest_reward(quest: dict) -> str:
    cfg = quest.get("config", {})
    msgs = cfg.get("messages", {})
    reward_name = _get(msgs, "rewardName", "reward_name")
    if reward_name: 
        return reward_name.strip()

    rewards_config = _get(cfg, "rewards_config", "rewardsConfig") or {}
    rewards = rewards_config.get("rewards", []) or cfg.get("rewards", [])
    
    reward_names = []
    for r in rewards:
        r_msgs = r.get("messages", {})
        name = _get(r_msgs, "name", "name_with_article", "nameWithArticle") or _get(r, "name", "title")
        if name: 
            reward_names.append(name.strip())
            
    return " + ".join(reward_names) if reward_names else "Vat pham trong game"

def get_expires_at(quest: dict) -> Optional[str]:
    return _get(quest.get("config", {}), "expiresAt", "expires_at")

def get_user_status(quest: dict) -> dict:
    us = _get(quest, "userStatus", "user_status")
    return us if isinstance(us, dict) else {}

def is_expired(quest: dict) -> bool:
    expires = get_expires_at(quest)
    if expires:
        try:
            exp_dt = datetime.fromisoformat(expires.replace("Z", "+00:00"))
            if exp_dt <= datetime.now(timezone.utc): 
                return True
        except Exception: 
            pass
    return False

def is_enrolled(quest: dict) -> bool:
    return bool(_get(get_user_status(quest), "enrolledAt", "enrolled_at"))

def is_completed(quest: dict) -> bool:
    return bool(_get(get_user_status(quest), "completedAt", "completed_at"))

def get_task_type(quest: dict) -> Optional[str]:
    tc = get_task_config(quest)
    if not tc or "tasks" not in tc: 
        return None
    
    for t in SUPPORTED_TASKS:
        if tc["tasks"].get(t) is not None: 
            return t
    
    if tc.get("tasks"):
        for task_key in tc["tasks"].keys():
            if tc["tasks"][task_key] is not None:
                return task_key
    
    return None

def get_seconds_needed(quest: dict) -> int:
    tc = get_task_config(quest)
    task_type = get_task_type(quest)
    if not tc or not task_type or "tasks" not in tc:
        return 0
    
    return tc["tasks"].get(task_type, {}).get("target", 0)

def get_seconds_done(quest: dict) -> float:
    task_type = get_task_type(quest)
    if not task_type:
        return 0
    
    return get_user_status(quest).get("progress", {}).get(task_type, {}).get("value", 0)

class QuestState:
    def __init__(self, idx, quest_dict):
        self.idx = idx
        self.qid = quest_dict.get("id")
        self.quest_raw = quest_dict
        self.name = get_quest_name(quest_dict)
        self.reward = get_quest_reward(quest_dict)
        self.task_type = get_task_type(quest_dict)
        self.needed = get_seconds_needed(quest_dict)
        self.done = get_seconds_done(quest_dict)
        self.last_tick = time.time()
        
        self.is_completed = is_completed(quest_dict)
        self.is_enrolled = is_enrolled(quest_dict)
        self.is_expired = is_expired(quest_dict)
        self.is_running = False
        
        if self.is_completed:
            self.status = "Done"
            self.done = self.needed
        elif self.is_expired:
            self.status = "Expired"
        elif not self.is_enrolled:
            self.status = "Unclaimed"
        else:
            self.status = "Pending"

    def update_progress(self, current_done):
        self.done = current_done
        self.last_tick = time.time()

class QuestFarmer:
    def __init__(self, api: DiscordQuestAPI):
        self.api = api
        self.states = {}
        self.is_running = False
        self.status_log = []

    def log_status(self, msg: str):
        timestamp = get_hanoi_time().strftime('%H:%M:%S')
        log_msg = f"[{timestamp}] {msg}"
        self.status_log.append(log_msg)
        if len(self.status_log) > 50:
            self.status_log.pop(0)
        print(log_msg)

    def fetch_quests(self):
        try:
            r = self.api.get("/quests/@me")
            if r.status_code == 200:
                data = r.json()
                quests = data.get("quests", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
                self.log_status(f"Lay duoc {len(quests)} quest tu API")
                return quests
            elif r.status_code == 429:
                retry_after = r.json().get("retry_after", 5)
                self.log_status(f"Rate limit - cho {retry_after}s")
                time.sleep(retry_after)
                return self.fetch_quests()
        except Exception as e:
            self.log_status(f"Loi fetch quests: {e}")
        return []

    def enroll_quest(self, qid: str) -> bool:
        for attempt in range(3):
            try:
                r = self.api.post(f"/quests/{qid}/enroll", {"location": 11, "is_targeted": False})
                self.log_status(f"Enroll {qid}: status {r.status_code}")
                
                if r.status_code in (200, 201, 204):
                    self.log_status(f"Enroll thanh cong: {qid}")
                    return True
                elif r.status_code == 400:
                    self.log_status(f"Bad request enroll {qid}: {r.text}")
                    return False
                elif r.status_code == 429:
                    retry_after = r.json().get("retry_after", 3)
                    self.log_status(f"Rate limit enroll - cho {retry_after}s")
                    time.sleep(retry_after + 1)
                    continue
                else:
                    self.log_status(f"Enroll fail {qid}: {r.status_code}")
                    
            except Exception as e:
                self.log_status(f"Exception enroll (attempt {attempt+1}): {e}")
                time.sleep(1)
        
        return False

    def complete_video(self, qid: str):
        st = self.states[qid]
        st.is_running = True
        self.log_status(f"Bat dau video: {st.name}")
        
        while st.done < st.needed:
            st.done += 7
            timestamp = min(st.needed, st.done)
            try:
                r = self.api.post(f"/quests/{qid}/video-progress", {"timestamp": timestamp + random.random()})
                if r.status_code == 200:
                    resp_json = r.json()
                    
                    if resp_json.get("completed_at"):
                        st.done = st.needed
                        self.log_status(f"Video quest completed: {st.name}")
                        break
                    
                    prog = resp_json.get("progress", {}).get("WATCH_VIDEO", {}).get("value", st.done)
                    st.update_progress(min(st.needed, max(st.done, prog)))
                    self.log_status(f"{st.name}: {int(st.done)}/{int(st.needed)}s")
                    
                elif r.status_code == 429:
                    retry_after = r.json().get("retry_after", 5)
                    self.log_status(f"Rate limit {st.name} - cho {retry_after}s")
                    time.sleep(retry_after + 1)
                    continue
                else:
                    self.log_status(f"Video progress error {r.status_code}: {st.name}")
            except Exception as e:
                self.log_status(f"Loi video progress: {e}")
            
            time.sleep(1)
        
        try: 
            self.api.post(f"/quests/{qid}/video-progress", {"timestamp": st.needed})
        except Exception as e:
            self.log_status(f"Loi final video progress: {e}")
        
        st.is_completed = True
        st.is_running = False
        st.status = "Done"
        self.log_status(f"Hoan thanh: {st.name}")

    def complete_heartbeat(self, qid: str):
        st = self.states[qid]
        st.is_running = True
        pid = random.randint(1000, 30000)
        stream_key = f"call:0:{pid}" if st.task_type and "STREAM" in st.task_type else "call:0:1"
        self.log_status(f"Bat dau activity: {st.name} ({st.task_type})")

        while st.done < st.needed:
            try:
                r = self.api.post(f"/quests/{qid}/heartbeat", {"stream_key": stream_key, "terminal": False})
                if r.status_code == 200:
                    body = r.json()
                    
                    progress_dict = body.get("progress", {})
                    prog = 0
                    for task_key in ["PLAY_ON_DESKTOP", "STREAM_ON_DESKTOP", "PLAY_ACTIVITY", "WATCH_VIDEO", "WATCH_VIDEO_ON_MOBILE"]:
                        if task_key in progress_dict:
                            task_prog = progress_dict[task_key].get("value", 0)
                            prog = max(prog, task_prog)
                    
                    st.update_progress(max(st.done, prog))
                    self.log_status(f"{st.name}: {int(st.done)}/{int(st.needed)}s")
                    
                    if body.get("completed_at") or st.done >= st.needed:
                        self.log_status(f"Activity quest completed: {st.name}")
                        break
                        
                elif r.status_code == 429:
                    retry_after = r.json().get("retry_after", 10)
                    self.log_status(f"Rate limit {st.name} - cho {retry_after}s")
                    time.sleep(retry_after + 1)
                    continue
                else:
                    self.log_status(f"Heartbeat error {r.status_code}: {st.name}")
            except Exception as e:
                self.log_status(f"Loi heartbeat: {e}")
            
            for _ in range(20):
                if st.done >= st.needed: 
                    break
                time.sleep(1)

        try: 
            self.api.post(f"/quests/{qid}/heartbeat", {"stream_key": stream_key, "terminal": True})
        except Exception as e:
            self.log_status(f"Loi final heartbeat: {e}")
        
        st.is_completed = True
        st.is_running = False
        st.status = "Done"
        self.log_status(f"Hoan thanh: {st.name}")

    def process_quest(self, qid: str):
        st = self.states.get(qid)
        if not st or st.is_completed: 
            return

        try:
            if not st.task_type:
                st.status = "Error"
                st.is_running = False
                self.log_status(f"{st.name} - Khong ho tro loai task nay")
                return
            
            if st.task_type in ("WATCH_VIDEO", "WATCH_VIDEO_ON_MOBILE"):
                self.complete_video(qid)
            elif st.task_type in ("PLAY_ON_DESKTOP", "STREAM_ON_DESKTOP", "PLAY_ACTIVITY"):
                self.complete_heartbeat(qid)
            else:
                st.status = "Error"
                st.is_running = False
                self.log_status(f"{st.name} - Task type khong xac dinh: {st.task_type}")
        except Exception as e:
            st.status = "Error"
            st.is_running = False
            self.log_status(f"Loi xu ly {st.name}: {str(e)}")

    def run(self):
        self.is_running = True
        self.log_status("Bat dau Quest Farmer...")
        
        try:
            quests = self.fetch_quests()
            self.log_status(f"Lay duoc {len(quests)} quest tu API")
            
            if len(quests) == 0:
                self.log_status("Khong co quest nao")
                self.is_running = False
                return
            
            expired_count = 0
            valid_count = 0
            no_task_count = 0
            completed_count = 0
            
            for i, q in enumerate(quests):
                qid = q.get("id")
                if qid:
                    self.states[qid] = QuestState(i + 1, q)
                    valid_count += 1
                    
                    if self.states[qid].is_completed:
                        completed_count += 1
                        self.log_status(f"{self.states[qid].name} - Da hoan thanh")
                    elif self.states[qid].is_expired:
                        expired_count += 1
                        self.log_status(f"{self.states[qid].name} - Het han")
                    elif not self.states[qid].task_type:
                        no_task_count += 1
                        self.log_status(f"{self.states[qid].name} - Khong co task type")
            
            self.log_status(f"Thong ke: Tong {valid_count} - Het han {expired_count} - Khong task {no_task_count} - Da lam {completed_count}")

            for qid, st in list(self.states.items()):
                if not st.is_enrolled and not st.is_completed and not st.is_expired and st.task_type:
                    if self.enroll_quest(qid):
                        st.is_enrolled = True
                        st.status = "Pending"
                        self.log_status(f"Nhan: {st.name}")
                    time.sleep(1)

            actionable_qids = [
                qid for qid, st in self.states.items() 
                if st.is_enrolled and not st.is_completed and not st.is_expired and st.status != "Error" and st.task_type
            ]

            self.log_status(f"Xu ly {len(actionable_qids)} quest co the lam")

            if actionable_qids:
                with ThreadPoolExecutor(max_workers=len(actionable_qids)) as executor:
                    futures = [executor.submit(self.process_quest, qid) for qid in actionable_qids]
                    
                    while any(not f.done() for f in futures):
                        time.sleep(3)
                
                self.log_status("Hoan thanh tat ca quest!")
            else:
                self.log_status("Khong co quest kha dung de xu ly")

        except Exception as e:
            self.log_status(f"Loi chinh: {str(e)}")
        
        self.is_running = False

async def fetch_guild_id_for_channel(token, channel_id):
    try:
        headers = {"Authorization": token, "Content-Type": "application/json"}
        async with aiohttp.ClientSession() as session:
            async with session.get(f"https://discord.com/api/v9/channels/{channel_id}", headers=headers) as response:
                if response.status == 200:
                    channel_data = await response.json()
                    return channel_data.get("guild_id")
                return None
    except Exception:
        return None

async def send_message_to_channel(token, channel_id, message_text, user_mention=None):
    try:
        headers = {
            "Authorization": token,
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        }
        
        if user_mention:
            content = f"{message_text} <@{user_mention}>"
        else:
            content = message_text
        
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"https://discord.com/api/v9/channels/{channel_id}/messages",
                headers=headers,
                json={"content": content}
            ) as response:
                return response.status in (200, 201)
    except Exception as e:
        print(f"Loi gui tin nhan: {e}")
        return False

class HangVoice:
    def __init__(self, token, channel_id, mute, deaf, stream, bot_index, guild_id=None):
        self.token = token
        self.channel_id = channel_id
        self.mute = mute
        self.deaf = deaf
        self.stream = stream
        self.bot_index = bot_index
        self.ws = None
        self.heartbeat_interval = None
        self.session_id = None
        self.resume_gateway_url = None
        self.last_sequence = None
        self.is_running = True
        self.reconnect_attempts = 0
        self.max_reconnect_attempts = 15
        self.heartbeat_task = None
        self.last_heartbeat_ack = True
        self.ws_connected = False
        self.guild_id = guild_id
        self.HEARTBEAT_TIMEOUT = 30
        self.user_id = None
        self.last_activity = time.time()
        self.idle_timeout = 300
        self.connected = False
        self.failed_attempts = 0
        self.max_failed_attempts = 5
        
    def update_status(self, status, details=""):
        with bot_lock:
            bot_status[self.bot_index] = {
                "status": status,
                "details": details,
                "timestamp": datetime.now().strftime('%H:%M:%S'),
                "reconnect_attempts": self.reconnect_attempts
            }
    
    async def connect(self):
        try:
            self.update_status("connecting", "Dang ket noi gateway")
            self.ws = await websockets.connect("wss://gateway.discord.gg/?v=9&encoding=json", 
                                             ping_interval=None,
                                             max_size=10_000_000,
                                             close_timeout=5)
            self.ws_connected = True
            self.connected = True
            self.failed_attempts = 0
            self.update_status("connected_gateway", "Da ket noi gateway")
            print(f"[User {self.bot_index}] Da Ket Noi Voi Gateway")
            
            await self.ws.send(json.dumps({
                "op": 2,
                "d": {
                    "token": self.token,
                    "capabilities": 16381,
                    "properties": {
                        "$os": "windows",
                        "$browser": "chrome",
                        "$device": "desktop"
                    },
                    "presence": {
                        "status": "online",
                        "since": 0,
                        "activities": [],
                        "afk": False
                    },
                    "intents": 641
                }
            }))
            print(f"[User {self.bot_index}] Da Gui Thong Tin Dang Nhap")
            
            if not self.guild_id:
                self.guild_id = await fetch_guild_id_for_channel(self.token, self.channel_id)
                if self.guild_id:
                    print(f"[User {self.bot_index}] Da Lay Guild ID: {self.guild_id}")
            
            while self.is_running and self.ws_connected:
                try:
                    data = await asyncio.wait_for(self.ws.recv(), timeout=self.HEARTBEAT_TIMEOUT)
                    self.last_activity = time.time()
                    self.failed_attempts = 0
                    await self.handle_event(json.loads(data))
                except asyncio.TimeoutError:
                    print(f"[User {self.bot_index}] Timeout, dang reconnect...")
                    self.failed_attempts += 1
                    if not self.last_heartbeat_ack or self.failed_attempts > 2:
                        self.ws_connected = False
                        self.connected = False
                        await self.reconnect()
                        break
                except websockets.exceptions.ConnectionClosed as e:
                    print(f"[User {self.bot_index}] Ket Noi Bi Dong (Code: {e.code}), Dang Reconnect...")
                    self.failed_attempts += 1
                    self.ws_connected = False
                    self.connected = False
                    await self.reconnect()
                    break
                except Exception as e:
                    print(f"[User {self.bot_index}] Loi: {type(e).__name__}: {e}")
                    self.failed_attempts += 1
                    await asyncio.sleep(2)
                    if self.failed_attempts > self.max_failed_attempts:
                        await self.reconnect()
                        break
                
        except Exception as e:
            print(f"[User {self.bot_index}] Loi Ket Noi: {type(e).__name__}: {e}")
            self.failed_attempts += 1
            self.ws_connected = False
            self.connected = False
            self.update_status("connect_error", str(e)[:50])
            await self.reconnect()
    
    async def start_stream(self):
        if not self.session_id or not self.stream or not self.connected:
            return False
            
        stream_payload = {
            "op": 18,
            "d": {
                "type": "guild",
                "guild_id": self.guild_id,
                "channel_id": self.channel_id,
                "preferred_region": "vietnam",
                "quality": 0,
                "framerate": 15,
                "width": 854,
                "height": 480
            }
        }
        
        try:
            await self.ws.send(json.dumps(stream_payload))
            print(f"[User {self.bot_index}] Da Gui Yeu Cau Bat Stream")
            return True
        except Exception as e:
            print(f"[User {self.bot_index}] Loi Bat Stream: {e}")
            return False
            
    async def reconnect(self):
        if not self.is_running:
            return
            
        self.reconnect_attempts += 1
        self.update_status("reconnecting", f"Lan {self.reconnect_attempts}")
        
        if self.reconnect_attempts > self.max_reconnect_attempts:
            print(f"[User {self.bot_index}] Vuot Qua So Lan Reconnect. Dat Lai...")
            self.reconnect_attempts = 0
            await asyncio.sleep(40)
            
        try:
            if self.ws is not None:
                try:
                    await self.ws.close()
                except:
                    pass
                finally:
                    self.ws = None
                    self.ws_connected = False
                    self.connected = False
            
            if self.heartbeat_task is not None:
                try:
                    self.heartbeat_task.cancel()
                except:
                    pass
                finally:
                    self.heartbeat_task = None
                
            wait_time = min(self.reconnect_attempts * 3, 25)
            print(f"[User {self.bot_index}] Cho {wait_time}s truoc khi reconnect...")
            await asyncio.sleep(wait_time)
            
            if not self.guild_id:
                self.guild_id = await fetch_guild_id_for_channel(self.token, self.channel_id)
            
            await self.connect()
                
        except Exception as e:
            print(f"[User {self.bot_index}] Loi Reconnect: {e}")
            self.update_status("error", str(e)[:50])
            await asyncio.sleep(5)
            if self.is_running:
                await self.reconnect()
    
    async def handle_event(self, data):
        op = data.get('op')
        t = data.get('t')
        d = data.get('d')
        s = data.get('s')
        
        if s is not None:
            self.last_sequence = s
            
        if op == 10:
            print(f"[User {self.bot_index}] Hello Event")
            self.heartbeat_interval = d['heartbeat_interval'] / 1000
            await self.start_heartbeat()
            
        elif op == 0:
            if t == "READY":
                self.session_id = d['session_id']
                self.resume_gateway_url = d.get('resume_gateway_url')
                self.user_id = d.get('user', {}).get('id')
                self.reconnect_attempts = 0
                self.failed_attempts = 0
                self.update_status("authenticated", f"User: {self.user_id}")
                print(f"[User {self.bot_index}] ✓ Da Login Thanh Cong")
                
                if not self.guild_id:
                    self.guild_id = await fetch_guild_id_for_channel(self.token, self.channel_id)
                    if not self.guild_id and 'guilds' in d and d['guilds']:
                        self.guild_id = random.choice(d['guilds']).get('id')
                
                await self.join_voice()
                
            elif t == "VOICE_STATE_UPDATE":
                user_id = d.get('user_id')
                if user_id == self.user_id:
                    if d.get('channel_id') and d.get('channel_id') != self.channel_id:
                        print(f"[User {self.bot_index}] Detected channel change, reconnecting...")
                        await asyncio.sleep(2)
                        await self.join_voice()
                        
            elif t == "VOICE_SERVER_UPDATE":
                print(f"[User {self.bot_index}] Voice Server Update")
                self.update_status("voice_update", "Cap nhat server voice")
                await asyncio.sleep(1)
                try:
                    await self.ensure_voice_connected()
                    if self.stream:
                        await self.start_stream()
                except Exception as e:
                    print(f"[User {self.bot_index}] Loi VOICE_SERVER_UPDATE: {e}")
                    await asyncio.sleep(2)
                    await self.join_voice()
                
        elif op == 9:
            resumable = data.get('d', False)
            print(f"[User {self.bot_index}] Session invalid, resumable: {resumable}")
            if not resumable:
                self.session_id = None
                self.last_sequence = None
            await asyncio.sleep(random.uniform(1, 5))
            await self.reconnect()
            
        elif op == 7:
            print(f"[User {self.bot_index}] Server request reconnect")
            await self.reconnect()
            
        elif op == 11:
            self.last_heartbeat_ack = True
    
    async def join_voice(self):
        if not self.is_running or not self.ws_connected:
            return
            
        try:
            print(f"[User {self.bot_index}] Ket Noi Vao Kenh: {self.channel_id}")
            self.update_status("joining_voice", self.channel_id)
            
            if not self.guild_id:
                self.guild_id = await fetch_guild_id_for_channel(self.token, self.channel_id)
                if not self.guild_id:
                    print(f"[User {self.bot_index}] Khong Lay Duoc Guild ID")
                    await asyncio.sleep(5)
                    return
            
            payload = {
                "op": 4,
                "d": {
                    "guild_id": self.guild_id,
                    "channel_id": self.channel_id,
                    "self_mute": True,
                    "self_deaf": True,
                    "self_video": False,
                    "self_stream": False
                }
            }
            
            await self.ws.send(json.dumps(payload))
            await asyncio.sleep(2)
            
            self.update_status("in_voice", "Dang o trong room")
            print(f"[User {self.bot_index}] ✓ Da Vao Room Voice (Am loa & Mic: TAT)")
            
        except websockets.exceptions.ConnectionClosed as e:
            print(f"[User {self.bot_index}] Connection closed: {e.code}")
            self.ws_connected = False
            self.connected = False
            await self.reconnect()
        except Exception as e:
            print(f"[User {self.bot_index}] Loi Join Voice: {e}")
            self.update_status("error", f"Join failed: {str(e)[:30]}")
            await asyncio.sleep(5)
            await self.rejoin_voice()
    
    async def ensure_voice_connected(self):
        if not self.is_running or not self.ws_connected:
            return
            
        try:
            if not self.guild_id:
                self.guild_id = await fetch_guild_id_for_channel(self.token, self.channel_id)
                
            payload = {
                "op": 4,
                "d": {
                    "guild_id": self.guild_id,
                    "channel_id": self.channel_id,
                    "self_mute": True,
                    "self_deaf": True,
                    "self_video": False,
                    "self_stream": False
                }
            }
            
            await self.ws.send(json.dumps(payload))
            await asyncio.sleep(1)
            
        except Exception as e:
            print(f"[User {self.bot_index}] Loi ensure_voice: {e}")
    
    async def rejoin_voice(self):
        if not self.is_running:
            return
            
        try:
            await asyncio.sleep(3)
            await self.join_voice()
        except Exception as e:
            print(f"[User {self.bot_index}] Loi rejoin: {e}")
            await asyncio.sleep(5)
            if self.is_running:
                await self.rejoin_voice()
    
    async def start_heartbeat(self):
        if self.heartbeat_task is not None:
            try:
                self.heartbeat_task.cancel()
            except:
                pass
        
        async def heartbeat_loop():
            print(f"[User {self.bot_index}] Heartbeat: {self.heartbeat_interval}s")
            
            initial_delay = random.random() * self.heartbeat_interval
            await asyncio.sleep(initial_delay)
            
            while self.is_running and self.ws_connected:
                try:
                    if not self.ws_connected:
                        break
                        
                    self.last_heartbeat_ack = False
                    
                    payload = {
                        "op": 1,
                        "d": self.last_sequence
                    }
                    
                    await self.ws.send(json.dumps(payload))
                    
                    ack_timeout = min(self.heartbeat_interval, 15)
                    for _ in range(int(ack_timeout * 2)):
                        if self.last_heartbeat_ack or not self.ws_connected:
                            break
                        await asyncio.sleep(0.5)
                    
                    if not self.last_heartbeat_ack and self.ws_connected:
                        print(f"[User {self.bot_index}] No heartbeat ACK, reconnecting...")
                        self.ws_connected = False
                        self.connected = False
                        await self.reconnect()
                        return
                    
                    await asyncio.sleep(self.heartbeat_interval)
                    
                except websockets.exceptions.ConnectionClosed as e:
                    print(f"[User {self.bot_index}] Heartbeat connection closed: {e.code}")
                    self.ws_connected = False
                    self.connected = False
                    await self.reconnect()
                    return
                except Exception as e:
                    print(f"[User {self.bot_index}] Heartbeat error: {e}")
                    if self.is_running:
                        await asyncio.sleep(5)
                        if self.ws_connected:
                            continue
                        else:
                            break
            
            if self.is_running and not self.ws_connected:
                print(f"[User {self.bot_index}] Heartbeat lost, reconnecting...")
                await self.reconnect()
        
        self.heartbeat_task = asyncio.create_task(heartbeat_loop())
    
    def start(self):
        try:
            print(f"[User {self.bot_index}] Bat Dau Chay")
            self.update_status("starting", "Khoi dong...")
            asyncio.run(self.connect())
        except KeyboardInterrupt:
            print(f"[User {self.bot_index}] Dung Boi Nguoi Dung")
            self.stop()
        except Exception as e:
            print(f"[User {self.bot_index}] Loi: {type(e).__name__}: {e}")
            self.update_status("fatal_error", str(e)[:50])
    
    def stop(self):
        self.is_running = False
        self.ws_connected = False
        self.connected = False
        self.update_status("stopped", "Da dung")
        
        if self.heartbeat_task is not None:
            try:
                self.heartbeat_task.cancel()
            except:
                pass
        
        if self.ws is not None:
            try:
                asyncio.run(self.ws.close())
            except:
                pass

intents = discord.Intents.all()
bot = commands.Bot(command_prefix=".", intents=intents)

user_checking_token = {}
user_claiming_badge = {}
user_orb_farmers = {}
active_sessions = {}
nhay_sessions = {}
treo_sessions = {}
one_token_sessions = {}

badge_names = {
    1: "Bravery",
    2: "Brilliance",
    3: "Balance"
}

def load_anti_data():
    if os.path.exists(anti_data_file):
        try:
            with open(anti_data_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except:
            return {"antiraid": {}, "antinuke": {}}
    return {"antiraid": {}, "antinuke": {}}

def save_anti_data(data):
    with open(anti_data_file, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def get_antiraid_status(guild_id):
    data = load_anti_data()
    return data.get("antiraid", {}).get(str(guild_id), False)

def set_antiraid_status(guild_id, status):
    data = load_anti_data()
    if "antiraid" not in data:
        data["antiraid"] = {}
    data["antiraid"][str(guild_id)] = status
    save_anti_data(data)

def get_antinuke_status(guild_id):
    data = load_anti_data()
    return data.get("antinuke", {}).get(str(guild_id), False)

def set_antinuke_status(guild_id, status):
    data = load_anti_data()
    if "antinuke" not in data:
        data["antinuke"] = {}
    data["antinuke"][str(guild_id)] = status
    save_anti_data(data)

def log_to_file(content, log_type="bot"):
    timestamp = get_hanoi_time().strftime("%Y-%m-%d %H:%M:%S")
    filename = f"log_{log_type}.txt"
    with open(filename, 'a', encoding='utf-8') as f:
        f.write(f"[{timestamp}] {content}\n")

async def send_log(content, log_type="bot"):
    try:
        if log_type == "antiraid":
            channel_id = CONFIG["ID_CHANNEL_LOG_ANTIRAID"]
        elif log_type == "antinuke":
            channel_id = CONFIG["ID_CHANNEL_LOG_ANTINUKE"]
        else:
            channel_id = CONFIG["ID_CHANNEL_LOG_BOT"]
        
        channel = bot.get_channel(channel_id)
        if channel:
            timestamp = get_hanoi_time().strftime("%Y-%m-%d %H:%M:%S")
            await channel.send(f"`[{timestamp}]` {content}")
    except Exception as e:
        print(f"Loi gui log: {e}")
    
    log_to_file(content, log_type)

async def send_to_log_channel(content="", embed=None, file_path=None):
    try:
        channel = bot.get_channel(CONFIG["ID_CHANNEL_LOG_BOT"])
        if channel:
            if file_path and os.path.exists(file_path):
                await channel.send(content, embed=embed, file=discord.File(file_path))
                os.remove(file_path)
            else:
                await channel.send(content, embed=embed)
    except Exception as e:
        print(f"Loi gui log channel: {e}")
        if file_path and os.path.exists(file_path):
            os.remove(file_path)

async def display_quests_embed(dm, quests_list, expired_count=0):
    if not quests_list:
        embed = discord.Embed(
            title="Khong co quest nao",
            description="Khong tim thay quest nao kha dung",
            color=discord.Color.red()
        )
        await dm.send(embed=embed)
        return
    
    embeds = []
    quests_per_embed = 10
    
    for i in range(0, len(quests_list), quests_per_embed):
        chunk = quests_list[i:i + quests_per_embed]
        embed = discord.Embed(
            title="Danh Sach Nhiem Vu",
            description=f"Trang {(i // quests_per_embed) + 1}/{(len(quests_list) - 1) // quests_per_embed + 1}",
            color=discord.Color.blue()
        )
        
        for st in chunk:
            status = "OK" if st.is_completed else "ERR" if st.status == "Error" else "RUN" if st.status == "Pending" else "NEW"
            reward_text = st.reward if st.reward else "Vat pham"
            task_type = st.task_type if st.task_type else "Khong xac dinh"
            
            field_value = f"Phan thuong: {reward_text}\nLoai: {task_type}\nTrang thai: {st.status}\nThoi gian: {int(st.done)}/{int(st.needed)}s"
            embed.add_field(name=f"{status} {st.name}", value=field_value, inline=False)
        
        embeds.append(embed)
    
    for embed in embeds:
        await dm.send(embed=embed)
    
    completed = sum(1 for st in quests_list if st.is_completed)
    pending = sum(1 for st in quests_list if st.status == "Pending")
    error = sum(1 for st in quests_list if st.status == "Error")
    unclaimed = sum(1 for st in quests_list if st.status == "Unclaimed")
    
    stats_embed = discord.Embed(
        title="Thong Ke",
        description="",
        color=discord.Color.purple()
    )
    stats_embed.add_field(name="Da hoan thanh", value=str(completed), inline=True)
    stats_embed.add_field(name="Dang lam", value=str(pending), inline=True)
    stats_embed.add_field(name="Loi", value=str(error), inline=True)
    stats_embed.add_field(name="Chua nhan", value=str(unclaimed), inline=True)
    stats_embed.add_field(name="Tong cong (con hieu luc)", value=str(len(quests_list)), inline=True)
    stats_embed.add_field(name="Het han", value=str(expired_count), inline=True)
    
    await dm.send(embed=stats_embed)

async def spam_nhay_loop(session_key, tokens, channels, messages, delay):
    token_idx = 0
    msg_idx = 0
    
    while session_key in nhay_sessions and nhay_sessions[session_key]:
        try:
            token = tokens[token_idx % len(tokens)]
            channel_id = channels[msg_idx % len(channels)]
            message = messages[msg_idx % len(messages)]
            
            await send_message_to_channel(token, channel_id, message)
            print(f"[NHAY] Token {token_idx + 1} -> Channel {msg_idx + 1}: Sent")
            
            token_idx += 1
            msg_idx += 1
            await asyncio.sleep(delay)
        except Exception as e:
            print(f"[NHAY] Error: {e}")
            await asyncio.sleep(2)

async def spam_treo_loop(session_key, tokens, channel_id, message, delay):
    token_idx = 0
    
    while session_key in treo_sessions and treo_sessions[session_key]:
        try:
            token = tokens[token_idx % len(tokens)]
            await send_message_to_channel(token, channel_id, message)
            print(f"[TREO] Token {token_idx + 1}: Sent")
            
            token_idx += 1
            await asyncio.sleep(delay)
        except Exception as e:
            print(f"[TREO] Error: {e}")
            await asyncio.sleep(2)

async def spam_one_token_loop(session_key, token, channels, message, delay):
    channel_idx = 0
    
    while session_key in one_token_sessions and one_token_sessions[session_key]:
        try:
            channel_id = channels[channel_idx % len(channels)]
            await send_message_to_channel(token, channel_id, message)
            print(f"[1TOKEN] Channel {channel_idx + 1}: Sent")
            
            channel_idx += 1
            await asyncio.sleep(delay)
        except Exception as e:
            print(f"[1TOKEN] Error: {e}")
            await asyncio.sleep(2)

@tasks.loop(seconds=3)
async def check_antinuke():
    for guild in bot.guilds:
        if get_antinuke_status(guild.id):
            try:
                async for action in guild.audit_logs(limit=1):
                    if action.action in [discord.AuditLogAction.ban, discord.AuditLogAction.kick]:
                        if action.user.id not in [CONFIG["ID_ADM"], CONFIG["ID_PHU_ADM"]]:
                            try:
                                await action.user.ban(reason="Anti-nuke - Vi pham")
                                await send_log(f"Ban {action.user} - Vi pham anti-nuke", "antinuke")
                            except:
                                pass
            except:
                pass

@bot.event
async def on_ready():
    if not check_antinuke.is_running():
        check_antinuke.start()
    print(f'✓ {bot.user} san sang!')
    print("COMMANDS:\n.room - Hang voice\n.orb - Farm quest\n.check - Check token\n.claim - Claim badge\n.antiraid - Anti-raid\n.antinuke - Anti-nuke\n.stop - Stop session\n.nhay - Spam nhay\n.treo - Spam treo\n.1token - Spam 1token\n")

@bot.event
async def on_member_join(member):
    try:
        role = member.guild.get_role(CONFIG["ID_ROLE_MEMBER"])
        if role:
            await member.add_roles(role)
            print(f"Da cap role MEMBER cho {member}")
    except Exception as e:
        print(f"Loi khi cap role: {e}")

@bot.event
async def on_member_update(before, after):
    if not after.bot:
        return
    
    guild = after.guild
    
    if not get_antiraid_status(guild.id):
        return
    
    if not before.bot and after.bot:
        return
    
    guild_members = [m for m in guild.members if m.bot]
    if after in guild_members:
        try:
            async for audit_action in guild.audit_logs(limit=5, action=discord.AuditLogAction.bot_add):
                if audit_action.target.id == after.id:
                    raider = audit_action.user
                    
                    if raider.id in [CONFIG["ID_ADM"], CONFIG["ID_PHU_ADM"]]:
                        return
                    
                    try:
                        await after.kick(reason="Anti-raid - Bot khong duoc phep")
                        await send_log(f"Kick bot: {after.name} - Nguoi them: {raider}", "antiraid")
                    except:
                        pass
                    
                    try:
                        lowest_role = guild.roles[-1]
                        await raider.add_roles(lowest_role)
                    except:
                        pass
                    
                    await send_log(f"Ha role {raider} - Vi them bot {after.name}", "antiraid")
                    break
        except Exception as e:
            print(f"Loi antiraid: {e}")

@bot.event
async def on_message(message):
    if message.author == bot.user:
        return
    
    await bot.process_commands(message)

@bot.command(name="antiraid")
async def antiraid_command(ctx, action: str = None):
    if ctx.author.id not in [CONFIG["ID_ADM"], CONFIG["ID_PHU_ADM"]]:
        await ctx.send("❌ Chi Admin duoc dung lenh nay!")
        return
    
    if action is None:
        current_status = get_antiraid_status(ctx.guild.id)
        status_text = "✓ DA BAT" if current_status else "✗ DA TAT"
        await ctx.send(f"Trang thai hien tai: {status_text}\nDung: `.antiraid on` hoac `.antiraid off`")
        return
    
    action = action.lower()
    
    if action == "on":
        set_antiraid_status(ctx.guild.id, True)
        embed = discord.Embed(
            title="✓ Anti-Raid BAT",
            description="Che do chong them bot da duoc kich hoat\nNguoi dung them bot se bi:\n❌ Bot bi kick\n🔴 Ha role user\n📋 Ghi log",
            color=discord.Color.green()
        )
        await ctx.send(embed=embed)
        await send_log(f"Anti-Raid BAT boi {ctx.author}", "antiraid")
    
    elif action == "off":
        set_antiraid_status(ctx.guild.id, False)
        embed = discord.Embed(
            title="✗ Anti-Raid TAT",
            description="Che do chong them bot da bi vo hieu hoa",
            color=discord.Color.red()
        )
        await ctx.send(embed=embed)
        await send_log(f"Anti-Raid TAT boi {ctx.author}", "antiraid")
    
    else:
        await ctx.send("Lenh khong hop le! Dung: `.antiraid on` hoac `.antiraid off`")

@bot.command(name="antinuke")
async def antinuke_command(ctx, action: str = None):
    if ctx.author.id not in [CONFIG["ID_ADM"], CONFIG["ID_PHU_ADM"]]:
        await ctx.send("❌ Chi Admin duoc dung lenh nay!")
        return
    
    if action is None:
        current_status = get_antinuke_status(ctx.guild.id)
        status_text = "✓ DA BAT" if current_status else "✗ DA TAT"
        await ctx.send(f"Trang thai hien tai: {status_text}\nDung: `.antinuke on` hoac `.antinuke off`")
        return
    
    action = action.lower()
    
    if action == "on":
        set_antinuke_status(ctx.guild.id, True)
        embed = discord.Embed(
            title="✓ Anti-Nuke BAT",
            description="Che do chong nuke da duoc kich hoat\nPhat hien va ban nguoi ban/kick khong duoc phep",
            color=discord.Color.green()
        )
        await ctx.send(embed=embed)
        await send_log(f"Anti-Nuke BAT boi {ctx.author}", "antinuke")
    
    elif action == "off":
        set_antinuke_status(ctx.guild.id, False)
        embed = discord.Embed(
            title="✗ Anti-Nuke TAT",
            description="Che do chong nuke da bi vo hieu hoa",
            color=discord.Color.red()
        )
        await ctx.send(embed=embed)
        await send_log(f"Anti-Nuke TAT boi {ctx.author}", "antinuke")
    
    else:
        await ctx.send("Lenh khong hop le! Dung: `.antinuke on` hoac `.antinuke off`")

@bot.command(name="check")
async def check_token_cmd(ctx):
    user_id = ctx.author.id
    
    try:
        user_checking_token[user_id] = True
        
        embed = discord.Embed(
            title="Check Token",
            description="Vui long gui file token de kiem tra",
            color=discord.Color.blue()
        )
        embed.add_field(name="Dinh dang file", value="File text (.txt) - moi token 1 dong", inline=False)
        embed.add_field(name="Vi du", value="token1\ntoken2\ntoken3", inline=False)
        
        dm = await ctx.author.create_dm()
        await dm.send(embed=embed)
        
        await ctx.send(f"{ctx.author.mention} - Hay kiem tra tin nhan rieng (DM) cua ban!")
        
    except Exception as e:
        await ctx.send(f"❌ Khong the gui tin nhan rieng. Ban co mo DM khong?")
        if user_id in user_checking_token:
            del user_checking_token[user_id]

@bot.command(name="claim")
async def claim_badge(ctx):
    user_id = ctx.author.id
    
    try:
        embed = discord.Embed(
            title="Claim Badge",
            description="Chon huy hieu de claim",
            color=discord.Color.gold()
        )
        
        class BadgeView(discord.ui.View):
            @discord.ui.button(label="Bravery", style=discord.ButtonStyle.primary)
            async def bravery(self, interaction: discord.Interaction, button: discord.ui.Button):
                user_claiming_badge[user_id] = 1
                await interaction.response.send_message("Kiem tra tin nhan rieng (DM) cua ban!", ephemeral=True)
                
                embed_send = discord.Embed(
                    title="Claim Bravery",
                    description="Gui token Discord de claim Bravery",
                    color=0x5865F2
                )
                
                try:
                    dm = await interaction.user.create_dm()
                    await dm.send(embed=embed_send)
                except:
                    await interaction.followup.send("❌ Khong the gui DM! Mo DM voi bot", ephemeral=True)
            
            @discord.ui.button(label="Brilliance", style=discord.ButtonStyle.danger)
            async def brilliance(self, interaction: discord.Interaction, button: discord.ui.Button):
                user_claiming_badge[user_id] = 2
                await interaction.response.send_message("Kiem tra tin nhan rieng (DM) cua ban!", ephemeral=True)
                
                embed_send = discord.Embed(
                    title="Claim Brilliance",
                    description="Gui token Discord de claim Brilliance",
                    color=0xFF0000
                )
                
                try:
                    dm = await interaction.user.create_dm()
                    await dm.send(embed=embed_send)
                except:
                    await interaction.followup.send("❌ Khong the gui DM! Mo DM voi bot", ephemeral=True)
            
            @discord.ui.button(label="Balance", style=discord.ButtonStyle.success)
            async def balance(self, interaction: discord.Interaction, button: discord.ui.Button):
                user_claiming_badge[user_id] = 3
                await interaction.response.send_message("Kiem tra tin nhan rieng (DM) cua ban!", ephemeral=True)
                
                embed_send = discord.Embed(
                    title="Claim Balance",
                    description="Gui token Discord de claim Balance",
                    color=0x7289DA
                )
                
                try:
                    dm = await interaction.user.create_dm()
                    await dm.send(embed=embed_send)
                except:
                    await interaction.followup.send("❌ Khong the gui DM! Mo DM voi bot", ephemeral=True)
        
        view = BadgeView()
        await ctx.send(embed=embed, view=view)
        
    except Exception as e:
        await ctx.send(f"❌ Loi: {e}")

def run_farmer_in_thread(farmer, user_id, dm):
    try:
        farmer.run()
    except Exception as e:
        print(f"Farm error: {e}")

@bot.command(name="orb")
async def orb_command(ctx):
    user_id = ctx.author.id
    
    if user_id in user_orb_farmers and user_orb_farmers[user_id].is_running:
        await ctx.send("❌ Ban dang chay phien quest farmer khac!")
        return
    
    try:
        dm = await ctx.author.create_dm()
        await dm.send("🔑 Gui **token Discord**:")
        
        def check_msg(msg):
            return msg.author == ctx.author and isinstance(msg.channel, discord.DMChannel)
        
        token_msg = await bot.wait_for('message', check=check_msg, timeout=300.0)
        token = token_msg.content.strip()
        
        if len(token) < 50:
            await dm.send("❌ Token khong hop le!")
            return
        
        build_number = fetch_latest_build_number()
        api = DiscordQuestAPI(token, build_number)
        
        if not api.validate_token():
            await dm.send("❌ Token khong hop le hoac het han!")
            return
        
        await dm.send(f"✅ Token hop le! User: {api.username}")
        await ctx.send(f"{ctx.author.mention} - Bot bat dau farm quest!")
        
        farmer = QuestFarmer(api)
        user_orb_farmers[user_id] = farmer
        
        result_embed = discord.Embed(
            title="ORB FARMER STARTED",
            description=f"User: {ctx.author}\nAccount: {api.username}",
            color=discord.Color.gold()
        )
        await send_to_log_channel(embed=result_embed)
        
        thread = threading.Thread(target=run_farmer_in_thread, args=(farmer, user_id, dm), daemon=False)
        thread.start()
        thread.join(timeout=None)
        
        quests_list = [st for st in farmer.states.values() if st.is_enrolled]
        expired_count = sum(1 for st in farmer.states.values() if st.is_expired)
        
        await display_quests_embed(dm, quests_list, expired_count)
        
        result_embed = discord.Embed(
            title="ORB FARMER FINISHED",
            description=f"User: {ctx.author}\nAccount: {api.username}",
            color=discord.Color.green()
        )
        await send_to_log_channel(embed=result_embed)
        
        if user_id in user_orb_farmers:
            del user_orb_farmers[user_id]
        
    except asyncio.TimeoutError:
        await dm.send("⏱️ Het thoi gian!")
        if user_id in user_orb_farmers:
            del user_orb_farmers[user_id]
    except Exception as e:
        print(f"Orb command error: {e}")
        try:
            await dm.send(f"❌ Loi: {e}")
        except:
            pass
        if user_id in user_orb_farmers:
            del user_orb_farmers[user_id]

def run_hang_voice_in_thread(hang_voice, user_id):
    try:
        hang_voice.start()
    except Exception as e:
        print(f"Hang voice error: {e}")

@bot.command(name="room")
async def room_command(ctx):
    user_id = ctx.author.id
    
    if user_id in active_sessions:
        await ctx.send("❌ Ban dang co phien hang voice khac!")
        return
    
    try:
        dm = await ctx.author.create_dm()
        await dm.send("🔑 Gui **token Discord**:")
        
        def check_msg(msg):
            return msg.author == ctx.author and isinstance(msg.channel, discord.DMChannel)
        
        token_msg = await bot.wait_for('message', check=check_msg, timeout=300.0)
        token = token_msg.content.strip()
        
        if len(token) < 50:
            await dm.send("❌ Token khong hop le!")
            return
        
        await dm.send("🎙️ Nhap **ID voice channel**:")
        channel_msg = await bot.wait_for('message', check=check_msg, timeout=300.0)
        channel_id = int(channel_msg.content.strip())
        
        await dm.send("✅ Cau hinh thanh cong!")
        await ctx.send(f"{ctx.author.mention} - Bot dang hang voice!")
        
        hang_voice = HangVoice(token, channel_id, True, True, False, user_id)
        active_sessions[user_id] = hang_voice
        
        result_embed = discord.Embed(
            title="HANG VOICE STARTED",
            description=f"User: {ctx.author}\nChannel: {channel_id}",
            color=discord.Color.blue()
        )
        await send_to_log_channel(embed=result_embed)
        
        thread = threading.Thread(target=run_hang_voice_in_thread, args=(hang_voice, user_id), daemon=False)
        thread.start()
        
        while user_id in active_sessions and hang_voice.is_running:
            await asyncio.sleep(1)
        
        hang_voice.stop()
        
        if user_id in active_sessions:
            del active_sessions[user_id]
        
        result_embed = discord.Embed(
            title="HANG VOICE STOPPED",
            description=f"User: {ctx.author}",
            color=discord.Color.red()
        )
        await send_to_log_channel(embed=result_embed)
        
    except asyncio.TimeoutError:
        await dm.send("⏱️ Het thoi gian!")
        if user_id in active_sessions:
            del active_sessions[user_id]
    except ValueError:
        await dm.send("❌ Channel ID khong hop le!")
    except Exception as e:
        print(f"Room command error: {e}")
        try:
            await dm.send(f"❌ Loi: {e}")
        except:
            pass
        if user_id in active_sessions:
            del active_sessions[user_id]

@bot.command(name="nhay")
async def nhay_command(ctx):
    user_id = ctx.author.id
    
    try:
        dm = await ctx.author.create_dm()
        await dm.send("📁 Gui file **tokens.txt** (moi token 1 dong):")
        
        def check_msg(msg):
            return msg.author == ctx.author and isinstance(msg.channel, discord.DMChannel)
        
        tokens_msg = await bot.wait_for('message', check=check_msg, timeout=300.0)
        
        if not tokens_msg.attachments:
            await dm.send("❌ Khong tim thay file!")
            return
        
        tokens_file = tokens_msg.attachments[0]
        tokens_content = await tokens_file.read()
        tokens = [line.decode().strip() for line in tokens_content.split(b'\n') if line.strip()]
        
        if not tokens:
            await dm.send("❌ File trong!")
            return
        
        await dm.send("📝 Nhap ID channel (nhap done de ngung):")
        channels = []
        
        while True:
            channel_msg = await bot.wait_for('message', check=check_msg, timeout=300.0)
            channel_id = channel_msg.content.strip()
            
            if channel_id.lower() == "done":
                break
            
            channels.append(channel_id)
        
        if not channels:
            await dm.send("❌ Chua nhap channel nao!")
            return
        
        await dm.send("📄 Gui file **ngon.txt** (moi dong la 1 tin nhan):")
        
        messages_msg = await bot.wait_for('message', check=check_msg, timeout=300.0)
        
        if not messages_msg.attachments:
            await dm.send("❌ Khong tim thay file!")
            return
        
        messages_file = messages_msg.attachments[0]
        messages_content = await messages_file.read()
        messages = [line.decode().strip() for line in messages_content.split(b'\n') if line.strip()]
        
        if not messages:
            await dm.send("❌ File trong!")
            return
        
        await dm.send("✅ Cau hinh thanh cong!\nDelay: 30 giay")
        
        result_embed = discord.Embed(
            title="NHAY STARTED",
            description=f"User: {ctx.author}\nTokens: {len(tokens)}\nChannels: {len(channels)}\nMessages: {len(messages)}",
            color=discord.Color.gold()
        )
        await send_to_log_channel(embed=result_embed)
        
        session_key = f"nhay_{user_id}"
        nhay_sessions[session_key] = True
        
        asyncio.create_task(spam_nhay_loop(session_key, tokens, channels, messages, 30))
        
    except asyncio.TimeoutError:
        await dm.send("⏱️ Het thoi gian!")
    except Exception as e:
        print(f"Nhay error: {e}")
        try:
            await dm.send(f"❌ Loi: {e}")
        except:
            pass

@bot.command(name="treo")
async def treo_command(ctx):
    user_id = ctx.author.id
    
    try:
        dm = await ctx.author.create_dm()
        await dm.send("📁 Gui file **tokens.txt** (moi token 1 dong):")
        
        def check_msg(msg):
            return msg.author == ctx.author and isinstance(msg.channel, discord.DMChannel)
        
        tokens_msg = await bot.wait_for('message', check=check_msg, timeout=300.0)
        
        if not tokens_msg.attachments:
            await dm.send("❌ Khong tim thay file!")
            return
        
        tokens_file = tokens_msg.attachments[0]
        tokens_content = await tokens_file.read()
        tokens = [line.decode().strip() for line in tokens_content.split(b'\n') if line.strip()]
        
        if not tokens:
            await dm.send("❌ File trong!")
            return
        
        await dm.send("🎙️ Nhap **ID channel**:")
        channel_msg = await bot.wait_for('message', check=check_msg, timeout=300.0)
        channel_id = channel_msg.content.strip()
        
        await dm.send("📄 Gui file **ngon.txt** (tong hop thanh 1 tin nhan):")
        
        messages_msg = await bot.wait_for('message', check=check_msg, timeout=300.0)
        
        if not messages_msg.attachments:
            await dm.send("❌ Khong tim thay file!")
            return
        
        messages_file = messages_msg.attachments[0]
        messages_content = await messages_file.read()
        combined_message = messages_content.decode().strip()
        
        if not combined_message:
            await dm.send("❌ File trong!")
            return
        
        await dm.send("✅ Cau hinh thanh cong!\nDelay: 30 giay")
        
        result_embed = discord.Embed(
            title="TREO STARTED",
            description=f"User: {ctx.author}\nTokens: {len(tokens)}\nChannel: {channel_id}",
            color=discord.Color.orange()
        )
        await send_to_log_channel(embed=result_embed)
        
        session_key = f"treo_{user_id}"
        treo_sessions[session_key] = True
        
        asyncio.create_task(spam_treo_loop(session_key, tokens, channel_id, combined_message, 30))
        
    except asyncio.TimeoutError:
        await dm.send("⏱️ Het thoi gian!")
    except Exception as e:
        print(f"Treo error: {e}")
        try:
            await dm.send(f"❌ Loi: {e}")
        except:
            pass

@bot.command(name="1token")
async def one_token_command(ctx):
    user_id = ctx.author.id
    
    try:
        dm = await ctx.author.create_dm()
        await dm.send("🔑 Gui **token**:")
        
        def check_msg(msg):
            return msg.author == ctx.author and isinstance(msg.channel, discord.DMChannel)
        
        token_msg = await bot.wait_for('message', check=check_msg, timeout=300.0)
        token = token_msg.content.strip()
        
        if len(token) < 50:
            await dm.send("❌ Token khong hop le!")
            return
        
        await dm.send("📝 Nhap ID channel (nhap done de ngung):")
        channels = []
        
        while True:
            channel_msg = await bot.wait_for('message', check=check_msg, timeout=300.0)
            channel_id = channel_msg.content.strip()
            
            if channel_id.lower() == "done":
                break
            
            channels.append(channel_id)
        
        if not channels:
            await dm.send("❌ Chua nhap channel nao!")
            return
        
        await dm.send("📄 Gui file **ngon.txt** (tong hop thanh 1 tin nhan):")
        
        messages_msg = await bot.wait_for('message', check=check_msg, timeout=300.0)
        
        if not messages_msg.attachments:
            await dm.send("❌ Khong tim thay file!")
            return
        
        messages_file = messages_msg.attachments[0]
        messages_content = await messages_file.read()
        combined_message = messages_content.decode().strip()
        
        if not combined_message:
            await dm.send("❌ File trong!")
            return
        
        await dm.send("✅ Cau hinh thanh cong!\nDelay: 30 giay")
        
        result_embed = discord.Embed(
            title="1TOKEN STARTED",
            description=f"User: {ctx.author}\nChannels: {len(channels)}",
            color=discord.Color.purple()
        )
        await send_to_log_channel(embed=result_embed)
        
        session_key = f"1token_{user_id}"
        one_token_sessions[session_key] = True
        
        asyncio.create_task(spam_one_token_loop(session_key, token, channels, combined_message, 30))
        
    except asyncio.TimeoutError:
        await dm.send("⏱️ Het thoi gian!")
    except Exception as e:
        print(f"1token error: {e}")
        try:
            await dm.send(f"❌ Loi: {e}")
        except:
            pass

@bot.command(name='stop')
async def stop_cmd(ctx):
    user_id = ctx.author.id
    stopped_any = False
    
    nhay_key = f"nhay_{user_id}"
    treo_key = f"treo_{user_id}"
    one_token_key = f"1token_{user_id}"
    
    if nhay_key in nhay_sessions:
        nhay_sessions[nhay_key] = False
        if nhay_key in nhay_sessions:
            del nhay_sessions[nhay_key]
        await ctx.send("✓ Da dung NHAY!")
        stopped_any = True
    
    if treo_key in treo_sessions:
        treo_sessions[treo_key] = False
        if treo_key in treo_sessions:
            del treo_sessions[treo_key]
        await ctx.send("✓ Da dung TREO!")
        stopped_any = True
    
    if one_token_key in one_token_sessions:
        one_token_sessions[one_token_key] = False
        if one_token_key in one_token_sessions:
            del one_token_sessions[one_token_key]
        await ctx.send("✓ Da dung 1TOKEN!")
        stopped_any = True
    
    if user_id in active_sessions:
        try:
            active_sessions[user_id].stop()
        except:
            pass
        if user_id in active_sessions:
            del active_sessions[user_id]
        await ctx.send("✓ Da dung ROOM!")
        stopped_any = True
    
    if not stopped_any:
        await ctx.send("❌ Khong co phien nao dang chay!")

@bot.event
async def on_command_error(ctx, error):
    print(f"Loi: {error}")
    try:
        await ctx.send(f"❌ Loi: {error}")
    except:
        pass

if __name__ == "__main__":
    TOKEN = CONFIG["TOKEN"]
    
    if not TOKEN:
        print("Khong tim thay DISCORD_TOKEN trong bien moi truong!")
        print("Tao file .env voi: DISCORD_TOKEN=your_token_here")
        exit(1)
    
    try:
        bot.run(TOKEN)
    except KeyboardInterrupt:
        print("Bot da dung")
    except Exception as e:
        print(f"Bot error: {e}")
