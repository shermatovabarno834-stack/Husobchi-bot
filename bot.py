import asyncio
from datetime import datetime, timedelta
import logging
import math
import os
import re
import sqlite3
import sys

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup

# ==========================================
# 1-QISM: SOZLAMALAR, BAZA VA FSM HOLATLARI
# ==========================================
TOKEN = os.getenv("BOT_TOKEN", "8835795588:AAELfe2VzYdYZ3TMkjJX_dECY24qpA95rRE")
DEFAULT_DB = (
    "/data/season_tracker.db" if os.path.isdir("/data") else "season_tracker.db"
)
DB_NAME = os.getenv("DB_PATH", DEFAULT_DB)
DEFAULT_AVG_PER_GAME = 250.0


class Database:

  def __init__(self, db_path: str):
    self.db_path = db_path
    db_dir = os.path.dirname(self.db_path)
    if db_dir:
      os.makedirs(db_dir, exist_ok=True)
    self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
    self.conn.row_factory = sqlite3.Row
    self.create_tables()

  def create_tables(self):
    with self.conn:
      self.conn.execute("""
                CREATE TABLE IF NOT EXISTS active_seasons (
                    user_id INTEGER PRIMARY KEY,
                    season_name TEXT NOT NULL,
                    start_date TEXT NOT NULL,
                    end_date TEXT NOT NULL,
                    target_points REAL NOT NULL,
                    current_points REAL NOT NULL DEFAULT 0,
                    avg_points_per_game REAL NOT NULL DEFAULT 250,
                    games_played INTEGER NOT NULL DEFAULT 0,
                    games_per_day REAL NOT NULL DEFAULT 0
                )
            """)
      self.conn.execute("""
                CREATE TABLE IF NOT EXISTS season_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    season_name TEXT NOT NULL,
                    start_date TEXT NOT NULL,
                    end_date TEXT NOT NULL,
                    finished_at TEXT NOT NULL,
                    target_points REAL NOT NULL,
                    collected_points REAL NOT NULL,
                    goal_reached INTEGER NOT NULL,
                    days_spent INTEGER NOT NULL,
                    games_played INTEGER NOT NULL DEFAULT 0
                )
            """)

  def get_active_season(self, user_id: int):
    cur = self.conn.cursor()
    cur.execute(
        "SELECT * FROM active_seasons WHERE user_id = ?", (user_id,)
    )
    return cur.fetchone()

  def start_new_season(
      self,
      user_id: int,
      season_name: str,
      duration_or_end: str,
      target_points: float,
      avg_points_per_game: float = DEFAULT_AVG_PER_GAME,
  ):
    now = datetime.now()
    end_dt = self._parse_end_date(now, duration_or_end)

    start_str = now.strftime("%Y-%m-%d %H:%M:%S")
    end_str = end_dt.strftime("%Y-%m-%d %H:%M:%S")

    with self.conn:
      old = self.get_active_season(user_id)
      if old:
        self._archive_season_internal(old, now)

      self.conn.execute(
          """
                INSERT INTO active_seasons (
                    user_id, season_name, start_date, end_date,
                    target_points, current_points, avg_points_per_game,
                    games_played, games_per_day
                ) VALUES (?, ?, ?, ?, ?, 0, ?, 0, 0)
                ON CONFLICT(user_id) DO UPDATE SET
                    season_name = excluded.season_name,
                    start_date = excluded.start_date,
                    end_date = excluded.end_date,
                    target_points = excluded.target_points,
                    current_points = 0,
                    avg_points_per_game = excluded.avg_points_per_game,
                    games_played = 0,
                    games_per_day = 0
                """,
          (
              user_id,
              season_name,
              start_str,
              end_str,
              target_points,
              avg_points_per_game,
          ),
      )

  def _archive_season_internal(self, row, finished_dt: datetime):
    start_dt = datetime.strptime(row["start_date"], "%Y-%m-%d %H:%M:%S")
    days_spent = max(1, (finished_dt.date() - start_dt.date()).days + 1)
    collected = float(row["current_points"])
    target = float(row["target_points"])
    goal_reached = 1 if collected >= target else 0

    self.conn.execute(
        """
            INSERT INTO season_history (
                user_id, season_name, start_date, end_date, finished_at,
                target_points, collected_points, goal_reached, days_spent, games_played
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
        (
            row["user_id"],
            row["season_name"],
            row["start_date"],
            row["end_date"],
            finished_dt.strftime("%Y-%m-%d %H:%M:%S"),
            target,
            collected,
            goal_reached,
            days_spent,
            row["games_played"],
        ),
    )

  def add_points(self, user_id: int, delta: float):
    season = self.get_active_season(user_id)
    if not season:
      return None
    new_points = max(0.0, float(season["current_points"]) + delta)
    with self.conn:
      self.conn.execute(
          "UPDATE active_seasons SET current_points = ? WHERE user_id = ?",
          (new_points, user_id),
      )
    return new_points

  def set_points(self, user_id: int, exact_points: float):
    season = self.get_active_season(user_id)
    if not season:
      return None
    new_points = max(0.0, exact_points)
    with self.conn:
      self.conn.execute(
          "UPDATE active_seasons SET current_points = ? WHERE user_id = ?",
          (new_points, user_id),
      )
    return new_points

  def add_games_played(self, user_id: int, games_delta: int):
    season = self.get_active_season(user_id)
    if not season:
      return None
    new_games = max(0, int(season["games_played"]) + games_delta)
    with self.conn:
      self.conn.execute(
          "UPDATE active_seasons SET games_played = ? WHERE user_id = ?",
          (new_games, user_id),
      )
    return new_games

  def update_game_settings(
      self, user_id: int, avg_per_game: float, games_per_day: float
  ):
    season = self.get_active_season(user_id)
    if not season:
      return False
    with self.conn:
      self.conn.execute(
          """
                UPDATE active_seasons
                SET avg_points_per_game = ?, games_per_day = ?
                WHERE user_id = ?
                """,
          (avg_per_game, games_per_day, user_id),
      )
    return True

  def get_history(self, user_id: int, limit: int = 15):
    cur = self.conn.cursor()
    cur.execute(
        """
            SELECT * FROM season_history
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
        (user_id, limit),
    )
    return cur.fetchall()

  @staticmethod
  def _parse_end_date(now: datetime, raw_input: str) -> datetime:
    text = raw_input.strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
      try:
        parsed = datetime.strptime(text, fmt)
        end_candidate = parsed.replace(hour=23, minute=59, second=59)
        if end_candidate <= now:
          return now + timedelta(days=1)
        return end_candidate
      except ValueError:
        continue

    match = re.search(r"\d+", text)
    days = int(match.group()) if match else 30
    days = max(1, min(days, 3650))
    return now + timedelta(days=days)


class NewSeasonStates(StatesGroup):
  waiting_name = State()
  waiting_duration_or_date = State()
  waiting_target = State()
  waiting_avg_per_game = State()


class AddPointsStates(StatesGroup):
  waiting_points_input = State()


class GameSettingsStates(StatesGroup):
  waiting_add_games = State()
  waiting_avg_per_game = State()
  waiting_games_per_day = State()


db = Database(DB_NAME)
  # ==========================================
# 2-QISM: TUGMALAR VA HISOB-KITOB MANTIQI
# ==========================================
def main_menu_kb() -> ReplyKeyboardMarkup:
  return ReplyKeyboardMarkup(
      keyboard=[
          [KeyboardButton(text="📊 Hisobot"), KeyboardButton(text="➕ Ochko qo‘shish")],
          [
              KeyboardButton(text="🎮 O‘yin / Temp sozlash"),
              KeyboardButton(text="🔄 Yangi sezon"),
          ],
          [KeyboardButton(text="📜 Tarix")],
      ],
      resize_keyboard=True,
  )


def skip_or_cancel_kb(skip_text: str = "⏭ O‘tkazib yuborish") -> ReplyKeyboardMarkup:
  return ReplyKeyboardMarkup(
      keyboard=[
          [KeyboardButton(text=skip_text)],
          [KeyboardButton(text="❌ Bekor qilish")],
      ],
      resize_keyboard=True,
  )


def cancel_kb() -> ReplyKeyboardMarkup:
  return ReplyKeyboardMarkup(
      keyboard=[[KeyboardButton(text="❌ Bekor qilish")]],
      resize_keyboard=True,
  )


def game_settings_kb() -> ReplyKeyboardMarkup:
  return ReplyKeyboardMarkup(
      keyboard=[
          [KeyboardButton(text="🎲 O‘ynalgan o‘yin qo‘shish")],
          [
              KeyboardButton(text="⚡ 1 o‘yin o‘rtacha ochkosi"),
              KeyboardButton(text="📅 Kunlik o‘yin soni"),
          ],
          [KeyboardButton(text="⬅️ Asosiy menyu")],
      ],
      resize_keyboard=True,
  )


def parse_number(text: str):
  cleaned = text.strip().replace(" ", "").replace(",", ".")
  try:
    return float(cleaned)
  except ValueError:
    return None


def build_report_text(season: sqlite3.Row) -> str:
  now = datetime.now()
  start_dt = datetime.strptime(season["start_date"], "%Y-%m-%d %H:%M:%S")
  end_dt = datetime.strptime(season["end_date"], "%Y-%m-%d %H:%M:%S")

  current_pts = float(season["current_points"])
  target_pts = float(season["target_points"])
  avg_per_game = float(season["avg_points_per_game"])
  games_played = int(season["games_played"])
  games_per_day = float(season["games_per_day"])

  remaining_pts = max(0.0, target_pts - current_pts)
  percent = (current_pts / target_pts * 100.0) if target_pts > 0 else 0.0

  days_elapsed = max(1, (now.date() - start_dt.date()).days + 1)
  total_seconds_left = (end_dt - now).total_seconds()
  days_left = max(0, math.ceil(total_seconds_left / 86400))

  current_daily_pace = current_pts / days_elapsed

  if remaining_pts <= 0:
    required_daily = 0.0
    required_weekly = 0.0
  elif days_left > 0:
    required_daily = remaining_pts / days_left
    required_weekly = required_daily * 7.0
  else:
    required_daily = remaining_pts
    required_weekly = remaining_pts * 7.0

  if remaining_pts <= 0:
    games_needed_text = "0 ta (Maqsad bajarilgan! 🎉)"
    days_by_games_text = "—"
  elif avg_per_game > 0:
    games_needed = math.ceil(remaining_pts / avg_per_game)
    games_needed_text = f"~{games_needed:,} ta (1 o‘yinda ~{avg_per_game:g} ochko)"

    if games_per_day > 0:
      est_days_games = math.ceil(games_needed / games_per_day)
      est_finish_by_games = (now + timedelta(days=est_days_games)).strftime(
          "%d.%m.%Y"
      )
      days_by_games_text = (
          f"~{est_days_games} kun (kuniga {games_per_day:g} o‘yin bilan,"
          f" taxminan {est_finish_by_games})"
      )
    else:
      days_by_games_text = (
          "kunlik o‘yin soni kiritilmagan (sozlamalardan qo‘shishingiz mumkin)"
      )
  else:
    games_needed_text = "1 o‘yin o‘rtacha ochkosi kiritilmagan"
    days_by_games_text = "—"

  if remaining_pts <= 0:
    eta_text = "Allaqachon maqsadga yetilgan! 🏆"
  elif current_daily_pace > 0:
    eta_days = math.ceil(remaining_pts / current_daily_pace)
    eta_date = now + timedelta(days=eta_days)
    if eta_date <= end_dt:
      eta_text = (
          f"~{eta_date.strftime('%d.%m.%Y')} ({eta_days} kundan keyin —"
          " ulgurasiz! ✅)"
      )
    else:
      eta_text = (
          f"~{eta_date.strftime('%d.%m.%Y')} ({eta_days} kundan keyin —"
          " sezon muddatidan kechroq ⚠️)"
      )
  else:
    eta_text = "Hali ochko yig‘ilmagan (hisoblab bo‘lmaydi)"

  status_line = (
      "🎉 <b>Tabriklaymiz! Maqsad ochkoga yetildi!</b>\n"
      if current_pts >= target_pts
      else ""
  )

  return (
      f"📊 <b>SEZON HISOBOTI: {season['season_name']}</b>\n"
      f"{status_line}"
      f"━━━━━━━━━━━━━━━━━━━━\n"
      f"📅 <b>Boshlangan sana:</b> {start_dt.strftime('%d.%m.%Y')}\n"
      f"🏁 <b>Tugash sanasi:</b> {end_dt.strftime('%d.%m.%Y')}\n"
      f"⏳ <b>Qolgan kunlar:</b> {days_left} kun (o‘tgan: {days_elapsed} kun)\n\n"
      f"💎 <b>Hozirgi ochko:</b> {current_pts:,.0f}\n"
      f"🎯 <b>Maqsad ochko:</b> {target_pts:,.0f}\n"
      f"📉 <b>Qolgan ochko:</b> {remaining_pts:,.0f}\n"
      f"📈 <b>Bajarilish foizi:</b> {percent:.2f}%\n\n"
      f"⚡ <b>Shu kungacha o‘rtacha kunlik temp:</b>"
      f" {current_daily_pace:,.1f} ochko/kun\n"
      f"🎯 <b>Zaruriy kunlik temp:</b> {required_daily:,.1f} ochko/kun\n"
      f"🗓 <b>Zaruriy haftalik temp:</b> {required_weekly:,.1f} ochko/hafta\n\n"
      f"🎮 <b>O‘ynalgan o‘yinlar:</b> {games_played} ta\n"
      f"🕹 <b>Taxminiy qolgan o‘yinlar:</b> {games_needed_text}\n"
      f"⏱ <b>O‘yinlar bo‘yicha muddat:</b> {days_by_games_text}\n\n"
      f"🔮 <b>Joriy temp saqlansa (ETA):</b> {eta_text}"
  )
  # ==========================================
# 3-QISM: HANDLERLAR VA ISHGA TUSHIRISH
# ==========================================
dp = Dispatcher(storage=MemoryStorage())


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
  await state.clear()
  season = db.get_active_season(message.from_user.id)
  if season:
    text = (
        f"Assalomu alaykum, <b>{message.from_user.full_name}</b>! 👋\n\n"
        f"Joriy faol sezon: <b>{season['season_name']}</b>\n"
        f"Ochko: <b>{float(season['current_points']):,.0f}</b> /"
        f" <b>{float(season['target_points']):,.0f}</b>\n\n"
        "Kerakli bo‘limni pastdagi menyudan tanlang yoki shunchaki yangi"
        " ochko (masalan, <code>+1500</code> yoki <code>14400</code>) yuboring!"
    )
  else:
    text = (
        f"Assalomu alaykum, <b>{message.from_user.full_name}</b>! 👋\n\n"
        "Bu bot o‘yin sezonidagi ochkolaringizni hisoblaydi, maqsadga"
        " qanchalik yaqinlashganingizni va qancha kun/o‘yin qolganini"
        " ko‘rsatadi.\n\n"
        "Boshlash uchun <b>«🔄 Yangi sezon»</b> tugmasini bosing yoki"
        " <code>/new_season</code> buyrug‘ini yuboring."
    )
  await message.answer(text, reply_markup=main_menu_kb())


@dp.message(F.text == "❌ Bekor qilish")
@dp.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
  await state.clear()
  await message.answer("Amal bekor qilindi.", reply_markup=main_menu_kb())


@dp.message(F.text == "⬅️ Asosiy menyu")
async def back_to_main(message: Message, state: FSMContext):
  await state.clear()
  await message.answer("Asosiy menyu:", reply_markup=main_menu_kb())


@dp.message(Command("new_season"))
@dp.message(F.text == "🔄 Yangi sezon")
async def start_new_season(message: Message, state: FSMContext):
  await state.clear()
  await state.set_state(NewSeasonStates.waiting_name)
  await message.answer(
      "🔄 <b>Yangi sezon boshlash</b>\n\n"
      "1-qadam: Yangi sezon nomini yoki raqamini kiriting.\n"
      "<i>Masalan: 12-Sezon yoki Kuzgi Sezon 2026</i>",
      reply_markup=cancel_kb(),
  )


@dp.message(NewSeasonStates.waiting_name)
async def process_season_name(message: Message, state: FSMContext):
  name = (message.text or "").strip()
  if len(name) < 1 or len(name) > 80:
    await message.answer(
        "Iltimos, 1 tadan 80 tagacha belgidan iborat sezon nomini kiriting:"
    )
    return

  await state.update_data(season_name=name)
  await state.set_state(NewSeasonStates.waiting_duration_or_date)
  await message.answer(
      "2-qadam: Sezon davomiyligini (kunlarda) yoki tugash sanasini"
      " kiriting.\n\n"
      "<i>Masalan:</i>\n"
      "• <code>89</code> (bugundan boshlab 89 kun)\n"
      "• <code>2027-03-15</code> yoki <code>15.03.2027</code> (aniq tugash"
      " sanasi)",
      reply_markup=cancel_kb(),
  )


@dp.message(NewSeasonStates.waiting_duration_or_date)
async def process_season_duration(message: Message, state: FSMContext):
  raw = (message.text or "").strip()
  now = datetime.now()
  parsed_end = db._parse_end_date(now, raw)

  has_date = any(
      fmt in raw
      for fmt in ("-", ".")
      if len(raw.replace("-", "").replace(".", "")) >= 6
  )
  has_num = re.search(r"\d+", raw) is not None
  if not has_date and not has_num:
    await message.answer(
        "Noto‘g‘ri format! Kun sonini (masalan, <code>89</code>) yoki sanani"
        " (masalan, <code>15.03.2027</code>) kiriting:"
    )
    return

  await state.update_data(duration_or_end=raw, preview_end=parsed_end)
  await state.set_state(NewSeasonStates.waiting_target)
  await message.answer(
      "3-qadam: Maqsad qilingan sovg‘a ochkosini kiriting.\n"
      "<i>Masalan: 62500</i>",
      reply_markup=cancel_kb(),
  )


@dp.message(NewSeasonStates.waiting_target)
async def process_season_target(message: Message, state: FSMContext):
  val = parse_number(message.text or "")
  if val is None or val <= 0:
    await message.answer(
        "Iltimos, 0 dan katta musbat son kiriting (masalan, <code>62500</code>):"
    )
    return

  await state.update_data(target_points=val)
  await state.set_state(NewSeasonStates.waiting_avg_per_game)
  await message.answer(
      "4-qadam (ixtiyoriy): Har bir o‘yindan o‘rtacha necha ochko tushishini"
      " kiriting.\n"
      f"Agar kiritmasangiz, standart qiymat (<b>{DEFAULT_AVG_PER_GAME:g}"
      " ochko/o‘yin</b>) ishlatiladi.",
      reply_markup=skip_or_cancel_kb("⏭ Standart (250) ishlatish"),
  )


@dp.message(NewSeasonStates.waiting_avg_per_game)
async def process_season_avg(message: Message, state: FSMContext):
  text = (message.text or "").strip()
  if text == "⏭ Standart (250) ishlatish":
    avg_game = DEFAULT_AVG_PER_GAME
  else:
    val = parse_number(text)
    if val is None or val < 0:
      await message.answer(
          "Noto‘g‘ri qiymat! Musbat son kiriting yoki «⏭ Standart (250)"
          " ishlatish» tugmasini bosing:"
      )
      return
    avg_game = val

  data = await state.get_data()
  db.start_new_season(
      user_id=message.from_user.id,
      season_name=data["season_name"],
      duration_or_end=data["duration_or_end"],
      target_points=data["target_points"],
      avg_points_per_game=avg_game,
  )
  await state.clear()

  season = db.get_active_season(message.from_user.id)
  end_dt = datetime.strptime(season["end_date"], "%Y-%m-%d %H:%M:%S")
  await message.answer(
      f"✅ <b>«{season['season_name']}» sezoni boshlandi!</b>\n\n"
      f"• Joriy ochko: <b>0</b>\n"
      f"• Maqsad ochko: <b>{float(season['target_points']):,.0f}</b>\n"
      f"• Tugash sanasi: <b>{end_dt.strftime('%d.%m.%Y')}</b>\n"
      f"• 1 o‘yin o‘rtacha ochkosi:"
      f" <b>{float(season['avg_points_per_game']):g}</b>\n\n"
      "Avvalgi sezon (agar mavjud bo‘lsa) tarixga saqlandi.",
      reply_markup=main_menu_kb(),
  )


@dp.message(Command("history"))
@dp.message(F.text == "📜 Tarix")
async def cmd_history(message: Message):
  rows = db.get_history(message.from_user.id, limit=15)
  if not rows:
    await message.answer(
        "📜 <b>Sezonlar tarixi hozircha bo‘sh.</b>\n"
        "Yangi sezon boshlaganingizda avvalgi sezon natijalari shu yerda"
        " saqlanadi.",
        reply_markup=main_menu_kb(),
    )
    return

  lines = ["📜 <b>OLDINGI SEZONLAR TARIXI</b>\n━━━━━━━━━━━━━━━━━━━━"]
  for idx, r in enumerate(rows, start=1):
    reached_str = "✅ Maqsadga yetilgan" if r["goal_reached"] else "❌ Yetilmagan"
    collected = float(r["collected_points"])
    target = float(r["target_points"])
    pct = (collected / target * 100.0) if target > 0 else 0.0
    lines.append(
        f"{idx}. <b>{r['season_name']}</b> — {reached_str}\n"
        f"   💎 Yig‘ilgan: <b>{collected:,.0f}</b> / {target:,.0f}"
        f" ({pct:.1f}%)\n"
        f"   ⏳ Davom etgan: <b>{r['days_spent']} kun</b> | 🎮 O‘yinlar:"
        f" <b>{r['games_played']} ta</b>"
    )

  await message.answer("\n\n".join(lines), reply_markup=main_menu_kb())


@dp.message(Command("report"))
@dp.message(F.text == "📊 Hisobot")
async def cmd_report(message: Message):
  season = db.get_active_season(message.from_user.id)
  if not season:
    await message.answer(
        "Sizda hali faol sezon yo‘q. Avval <b>«🔄 Yangi sezon»</b> tugmasi"
        " orqali sezon boshlang.",
        reply_markup=main_menu_kb(),
    )
    return

  await message.answer(build_report_text(season), reply_markup=main_menu_kb())


@dp.message(F.text == "➕ Ochko qo‘shish")
async def btn_add_points(message: Message, state: FSMContext):
  season = db.get_active_season(message.from_user.id)
  if not season:
    await message.answer(
        "Avval faol sezon boshlang (<b>«🔄 Yangi sezon»</b>).",
        reply_markup=main_menu_kb(),
    )
    return

  await state.set_state(AddPointsStates.waiting_points_input)
  await message.answer(
      "➕ <b>Ochko kiritish</b>\n\n"
      f"Hozirgi ochko: <b>{float(season['current_points']):,.0f}</b>\n\n"
      "Qanday kiritishni tanlang:\n"
      "• <code>+1500</code> — joriy ochkoga <b>1 500 qo‘shadi</b>\n"
      "• <code>-500</code> — joriy ochkodan <b>500 ayiradi</b>\n"
      "• <code>14400</code> — umumiy ochkoni to‘g‘ridan-to‘g‘ri <b>14 400</b>"
      " qilib o‘rnatadi",
      reply_markup=cancel_kb(),
  )


@dp.message(AddPointsStates.waiting_points_input)
async def process_points_input(message: Message, state: FSMContext):
  raw = (message.text or "").strip()
  season = db.get_active_season(message.from_user.id)
  if not season:
    await state.clear()
    await message.answer("Faol sezon topilmadi.", reply_markup=main_menu_kb())
    return

  is_delta = raw.startswith("+") or raw.startswith("-")
  num = parse_number(raw)
  if num is None:
    await message.answer(
        "Iltimos, to‘g‘ri son kiriting! Masalan: <code>+1500</code> yoki"
        " <code>14400</code>"
    )
    return

  if is_delta:
    new_pts = db.add_points(message.from_user.id, num)
    action_desc = (
        f"<b>{num:+,.0f}</b> qo‘shildi/ayirildi"
        if num != 0
        else "o‘zgarishsiz qoldi"
    )
  else:
    if num < 0:
      await message.answer(
          "Umumiy ochko manfiy bo‘lishi mumkin emas. Ayirish uchun"
          " <code>-500</code> ko‘rinishida yozing:"
      )
      return
    new_pts = db.set_points(message.from_user.id, num)
    action_desc = f"umumiy ochko <b>{num:,.0f}</b> qilib yangilandi"

  await state.clear()
  target = float(season["target_points"])
  pct = (new_pts / target * 100.0) if target > 0 else 0.0
  rem = max(0.0, target - new_pts)

  await message.answer(
      f"✅ Bajarildi ({action_desc})!\n\n"
      f"💎 <b>Hozirgi ochko:</b> {new_pts:,.0f} / {target:,.0f} ({pct:.2f}%)\n"
      f"📉 <b>Qolgan ochko:</b> {rem:,.0f}",
      reply_markup=main_menu_kb(),
  )


@dp.message(F.text == "🎮 O‘yin / Temp sozlash")
async def btn_game_settings(message: Message, state: FSMContext):
  await state.clear()
  season = db.get_active_season(message.from_user.id)
  if not season:
    await message.answer(
        "Avval faol sezon boshlang (<b>«🔄 Yangi sezon»</b>).",
        reply_markup=main_menu_kb(),
    )
    return

  await message.answer(
      "🎮 <b>O‘yin va temp sozlamalari</b>\n\n"
      f"• O‘ynalgan o‘yinlar: <b>{int(season['games_played'])} ta</b>\n"
      f"• 1 o‘yindan o‘rtacha ochko:"
      f" <b>{float(season['avg_points_per_game']):g}</b>\n"
      f"• Kunlik o‘yin soni:"
      f" <b>{float(season['games_per_day']):g} ta/kun</b>\n\n"
      "Nimani o‘zgartirmoqchisiz?",
      reply_markup=game_settings_kb(),
  )


@dp.message(F.text == "🎲 O‘ynalgan o‘yin qo‘shish")
async def ask_add_games(message: Message, state: FSMContext):
  await state.set_state(GameSettingsStates.waiting_add_games)
  await message.answer(
      "Nechta o‘yin o‘ynaganingizni kiriting (masalan, <code>5</code>):",
      reply_markup=cancel_kb(),
  )


@dp.message(GameSettingsStates.waiting_add_games)
async def save_add_games(message: Message, state: FSMContext):
  val = parse_number(message.text or "")
  if val is None or val <= 0 or not val.is_integer():
    await message.answer(
        "Iltimos, butun musbat son kiriting (masalan, <code>5</code>):"
    )
    return

  total_games = db.add_games_played(message.from_user.id, int(val))
  await state.clear()
  await message.answer(
      f"✅ <b>{int(val)} ta</b> o‘yin qo‘shildi! Jami o‘ynalgan o‘yinlar:"
      f" <b>{total_games} ta</b>.",
      reply_markup=main_menu_kb(),
  )


@dp.message(F.text == "⚡ 1 o‘yin o‘rtacha ochkosi")
async def ask_avg_per_game(message: Message, state: FSMContext):
  await state.set_state(GameSettingsStates.waiting_avg_per_game)
  await message.answer(
      "1 ta o‘yindan o‘rtacha necha ochko olishingizni kiriting (masalan,"
      " <code>320</code>):",
      reply_markup=cancel_kb(),
  )


@dp.message(GameSettingsStates.waiting_avg_per_game)
async def save_avg_per_game(message: Message, state: FSMContext):
  val = parse_number(message.text or "")
  if val is None or val <= 0:
    await message.answer(
        "Iltimos, 0 dan katta son kiriting (masalan, <code>320</code>):"
    )
    return

  season = db.get_active_season(message.from_user.id)
  if season:
    db.update_game_settings(
        message.from_user.id, val, float(season["games_per_day"])
    )
  await state.clear()
  await message.answer(
      f"✅ 1 o‘yindan o‘rtacha ochko <b>{val:g}</b> qilib yangilandi.",
      reply_markup=main_menu_kb(),
  )


@dp.message(F.text == "📅 Kunlik o‘yin soni")
async def ask_games_per_day(message: Message, state: FSMContext):
  await state.set_state(GameSettingsStates.waiting_games_per_day)
  await message.answer(
      "Kuniga o‘rtacha nechta o‘yin o‘ynashingizni kiriting (masalan,"
      " <code>6</code>):",
      reply_markup=cancel_kb(),
  )


@dp.message(GameSettingsStates.waiting_games_per_day)
async def save_games_per_day(message: Message, state: FSMContext):
  val = parse_number(message.text or "")
  if val is None or val < 0:
    await message.answer(
        "Iltimos, manfiy bo‘lmagan son kiriting (masalan, <code>6</code>):"
    )
    return

  season = db.get_active_season(message.from_user.id)
  if season:
    db.update_game_settings(
        message.from_user.id, float(season["avg_points_per_game"]), val
    )
  await state.clear()
  await message.answer(
      f"✅ Kunlik o‘yin soni <b>{val:g} ta/kun</b> qilib yangilandi.",
      reply_markup=main_menu_kb(),
  )


@dp.message(F.text)
async def quick_points_handler(message: Message):
  raw = (message.text or "").strip()
  season = db.get_active_season(message.from_user.id)

  is_delta = raw.startswith("+") or raw.startswith("-")
  num = parse_number(raw)

  if num is not None and re.fullmatch(r"[+-]?[\d\s.,]+", raw):
    if not season:
      await message.answer(
          "Avval faol sezon boshlang (<b>«🔄 Yangi sezon»</b>).",
          reply_markup=main_menu_kb(),
      )
      return

    if is_delta:
      new_pts = db.add_points(message.from_user.id, num)
      info = f"<b>{num:+,.0f}</b> ochko qo‘shildi/ayirildi"
    else:
      if num < 0:
        await message.answer(
            "Manfiy qiymatni ayirish uchun <code>-500</code> deb yozing."
        )
        return
      new_pts = db.set_points(message.from_user.id, num)
      info = f"umumiy ochko <b>{num:,.0f}</b> qilib belgilandi"

    target = float(season["target_points"])
    pct = (new_pts / target * 100.0) if target > 0 else 0.0
    rem = max(0.0, target - new_pts)
    await message.answer(
        f"✅ {info}!\n"
        f"💎 Hozir: <b>{new_pts:,.0f}</b> / {target:,.0f} ({pct:.2f}%)\n"
        f"📉 Qolgan: <b>{rem:,.0f}</b>",
        reply_markup=main_menu_kb(),
    )
    return

  await message.answer(
      "Tushunarsiz buyruq. Menyudagi tugmalardan foydalaning yoki ochko"
      " kiriting (masalan: <code>+1500</code> yoki <code>14400</code>).",
      reply_markup=main_menu_kb(),
  )


async def main():
  bot = Bot(
      token=TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML)
  )
  print("Sezon hisoblagich bot ishga tushdi...")
  await dp.start_polling(bot)


if __name__ == "__main__":
  logging.basicConfig(level=logging.INFO, stream=sys.stdout)
  try:
    asyncio.run(main())
  except KeyboardInterrupt:
    print("Bot to‘xtatildi.")
  
