env = Environment(loader=FileSystemLoader("templates"))
app.mount("/static", StaticFiles(directory="static"), name="static")

from datetime import datetime, date, time, timedelta
from typing import List, Optional
from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.responses import HTMLResponse, Response, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import (create_engine, Column, Integer, String, Date, Time, Float,
                        ForeignKey, DateTime, UniqueConstraint, and_)
from sqlalchemy.orm import declarative_base, sessionmaker, relationship, Session
from jinja2 import Environment, FileSystemLoader
import secrets

# ---------- CONFIG ORARI ----------
# Fasce fisse mattina/pomeriggio
MORNING_START = "09:00"
MORNING_END   = "13:00"  # ultimo selezionabile deve finire qui
AFTERNOON_START = "15:00"
AFTERNOON_END   = "19:00"  # ultimo selezionabile deve finire qui

SLOT_STEP_MIN = 30   # intervallo griglia slot
BUFFER_MIN    = 0    # mantienilo a 0 per ora; se vuoi margine tra appuntamenti, porta a 10+

# ---------- App & Templates ----------
app = FastAPI(title="Barber Booking")
app.mount("/static", StaticFiles(directory="static"), name="static")
env = Environment(loader=FileSystemLoader("templates"))

# ---------- DB ----------
engine = create_engine("sqlite:///booking.db", connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
Base = declarative_base()

# ---------- MODELS ----------
class Barber(Base):
    __tablename__ = "barbers"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    slug = Column(String, unique=True, nullable=False)
    phone = Column(String)
    location = Column(String)
    street = Column(String)     # NOVITÀ: via/indirizzo
    city = Column(String)       # NOVITÀ: città
    services = relationship("Service", back_populates="barber", cascade="all, delete")
    hours = relationship("WorkingHour", back_populates="barber", cascade="all, delete")
    dayoffs = relationship("DayOff", back_populates="barber", cascade="all, delete")
    appointments = relationship("Appointment", back_populates="barber", cascade="all, delete")

class Service(Base):
    __tablename__ = "services"
    id = Column(Integer, primary_key=True)
    barber_id = Column(Integer, ForeignKey("barbers.id"), nullable=False)
    name = Column(String, nullable=False)
    duration_min = Column(Integer, nullable=False)
    price = Column(Float, nullable=True)
    barber = relationship("Barber", back_populates="services")
    __table_args__ = (UniqueConstraint("barber_id","name", name="uq_service_per_barber"),)

class WorkingHour(Base):
    __tablename__ = "working_hours"
    id = Column(Integer, primary_key=True)
    barber_id = Column(Integer, ForeignKey("barbers.id"), nullable=False)
    weekday = Column(Integer, nullable=False)  # 1=Mon ... 7=Sun
    start = Column(Time, nullable=False)
    end = Column(Time, nullable=False)
    barber = relationship("Barber", back_populates="hours")
    __table_args__ = (UniqueConstraint("barber_id","weekday", name="uq_hours_per_day"),)

class DayOff(Base):
    __tablename__ = "day_offs"
    id = Column(Integer, primary_key=True)
    barber_id = Column(Integer, ForeignKey("barbers.id"), nullable=False)
    date = Column(Date, nullable=False)
    barber = relationship("Barber", back_populates="dayoffs")
    __table_args__ = (UniqueConstraint("barber_id","date", name="uq_dayoff"),)

class Appointment(Base):
    __tablename__ = "appointments"
    id = Column(Integer, primary_key=True)
    barber_id = Column(Integer, ForeignKey("barbers.id"), nullable=False)
    service_id = Column(Integer, ForeignKey("services.id"), nullable=False)
    customer_name = Column(String, nullable=False)
    customer_phone = Column(String, nullable=False)
    day = Column(Date, nullable=False)
    start_time = Column(Time, nullable=False)
    end_time = Column(Time, nullable=False)
    status = Column(String, default="booked")  # booked/cancelled/blocked/completed
    code = Column(String, unique=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    barber = relationship("Barber", back_populates="appointments")

Base.metadata.create_all(engine)

def get_db():
    db = SessionLocal()
    try: yield db
    finally: db.close()

# ---------- SCHEMAS ----------
class ServiceIn(BaseModel):
    name: str
    duration_min: int
    price: Optional[float] = None

class BarberIn(BaseModel):
    name: str
    slug: str
    phone: Optional[str] = None
    location: Optional[str] = None
    street: Optional[str] = None
    city: Optional[str] = None

class WorkingHourIn(BaseModel):
    weekday: int  # 1-7
    start: str    # "09:00"
    end: str      # "18:00"

class DayOffIn(BaseModel):
    date: date

class Slot(BaseModel):
    start: str
    end: str

class BookingIn(BaseModel):
    service_id: int
    day: date
    start_time: str  # "10:30"
    customer_name: str
    customer_phone: str

class BlockIn(BaseModel):
    day: date
    start_time: str
    duration_min: int = 15

# ---------- HELPERS ----------
def time_from_str(s: str) -> time:
    return datetime.strptime(s, "%H:%M").time()
def time_to_str(t: time) -> str:
    return t.strftime("%H:%M")
def add_minutes(t: time, minutes: int) -> time:
    dt = datetime.combine(date.today(), t) + timedelta(minutes=minutes)
    return dt.time()
def overlaps(a_start: time, a_end: time, b_start: time, b_end: time) -> bool:
    return max(a_start, b_start) < min(a_end, b_end)

def ensure_block_service(db: Session, barber_id: int) -> Service:
    srv = db.query(Service).filter_by(barber_id=barber_id, name="__BLOCK__").first()
    if not srv:
        srv = Service(barber_id=barber_id, name="__BLOCK__", duration_min=15, price=None)
        db.add(srv); db.commit()
    return srv

# ---------- ENDPOINTS: Barbieri/Servizi/Orari ----------
@app.post("/barbers", response_model=dict)
def create_barber(data: BarberIn, db: Session = Depends(get_db)):
    if db.query(Barber).filter_by(slug=data.slug).first():
        raise HTTPException(400, "Slug già in uso")
    b = Barber(
        name=data.name, slug=data.slug, phone=data.phone, location=data.location,
        street=data.street, city=data.city
    )
    db.add(b); db.commit()
    return {
        "id": b.id,
        "public_link": f"/b/{b.slug}",
        "agenda_link": f"/barber/{b.slug}/today-ui"
    }


@app.post("/barbers/{slug}/services")
def add_service(slug: str, s: ServiceIn, db: Session = Depends(get_db)):
    b = db.query(Barber).filter_by(slug=slug).first() or HTTPException(404, "Barbiere non trovato")
    if isinstance(b, HTTPException): raise b
    srv = Service(barber_id=b.id, name=s.name, duration_min=s.duration_min, price=s.price)
    db.add(srv); db.commit(); return {"service_id": srv.id}

@app.get("/barbers/{slug}/services-list")
def services_list(slug: str, db: Session = Depends(get_db)):
    b = db.query(Barber).filter_by(slug=slug).first()
    if not b: raise HTTPException(404, "Barbiere non trovato")
    services = db.query(Service).filter_by(barber_id=b.id).order_by(Service.name.asc()).all()
    return [{"id": s.id, "name": s.name, "duration_min": s.duration_min, "price": s.price} for s in services]

@app.post("/barbers/{slug}/hours")
def set_hours(slug: str, hours: List[WorkingHourIn], db: Session = Depends(get_db)):
    b = db.query(Barber).filter_by(slug=slug).first() or HTTPException(404, "Barbiere non trovato")
    if isinstance(b, HTTPException): raise b
    db.query(WorkingHour).filter_by(barber_id=b.id).delete()
    for h in hours:
        db.add(WorkingHour(barber_id=b.id, weekday=h.weekday, start=time_from_str(h.start), end=time_from_str(h.end)))
    db.commit(); return {"ok": True}

@app.post("/barbers/{slug}/dayoff")
def add_dayoff(slug: str, item: DayOffIn, db: Session = Depends(get_db)):
    b = db.query(Barber).filter_by(slug=slug).first() or HTTPException(404, "Barbiere non trovato")
    if isinstance(b, HTTPException): raise b
    db.add(DayOff(barber_id=b.id, date=item.date)); db.commit(); return {"ok": True}

# ---------- ENDPOINTS: Slot & Prenotazioni lato cliente ----------
@app.get("/b/{slug}/slots", response_model=List[Slot])
def get_slots(slug: str, service_id: int, day: date, db: Session = Depends(get_db)):
    b = db.query(Barber).filter_by(slug=slug).first() or HTTPException(404, "Barbiere non trovato")
    if isinstance(b, HTTPException): raise b
    srv = db.query(Service).filter_by(id=service_id, barber_id=b.id).first()
    if not srv: raise HTTPException(404, "Servizio non trovato")

    # Chiuso per ferie/giorno off?
    if db.query(DayOff).filter_by(barber_id=b.id, date=day).first():
        return []

    # Orario di lavoro configurato per quel giorno?
    weekday = day.isoweekday()  # 1=lun ... 7=dom
    wh = db.query(WorkingHour).filter_by(barber_id=b.id, weekday=weekday).first()
    if not wh:
        return []  # nessun orario → niente slot

    # Appuntamenti presi (non mostriamo quegli slot)
    appts = db.query(Appointment).filter(
        Appointment.barber_id==b.id,
        Appointment.day==day,
        Appointment.status.in_(["booked","blocked","completed"])
    ).all()
    taken = [(a.start_time, a.end_time) for a in appts]

    # Helper locali
    def t(s: str) -> time: return datetime.strptime(s, "%H:%M").time()
    def in_range(seg_start: time, seg_end: time, w_start: time, w_end: time):
        # intersezione tra segmento (mattina/pomeriggio) e working hour del giorno
        start = max(seg_start, w_start)
        end   = min(seg_end, w_end)
        return (start, end) if start < end else None

    # Segments mattina/pomeriggio fissi
    segments = [
        (t(MORNING_START), t(MORNING_END)),
        (t(AFTERNOON_START), t(AFTERNOON_END)),
    ]

    slots: List[Slot] = []
    service_dur = srv.duration_min

    for seg in segments:
        seg_rng = in_range(seg[0], seg[1], wh.start, wh.end)
        if not seg_rng:
            continue
        seg_start, seg_end = seg_rng

        # Genera griglia a step SLOT_STEP_MIN
        cur_dt = datetime.combine(day, seg_start)
        end_dt = datetime.combine(day, seg_end)

        while cur_dt < end_dt:
            s_time = cur_dt.time()
            e_time = (cur_dt + timedelta(minutes=service_dur)).time()
            # lo slot è valido se FINISCE entro il segmento (ultimo selezionabile 12:30 / 18:30)
            if datetime.combine(day, e_time) <= end_dt:
                # consideriamo anche il buffer alla fine dello slot
                e_time_with_buffer = (datetime.combine(day, e_time) + timedelta(minutes=BUFFER_MIN)).time()
                # niente sovrapposizioni rispetto agli appuntamenti esistenti (con buffer)
                def busy_with_buffer(a_start, a_end):
                    a_end_buf = (datetime.combine(day, a_end) + timedelta(minutes=BUFFER_MIN)).time()
                    return max(s_time, a_start) < min(e_time_with_buffer, a_end_buf)

                if not any(busy_with_buffer(a, b_) for (a, b_) in taken):
                    slots.append(Slot(start=s_time.strftime("%H:%M"), end=e_time.strftime("%H:%M")))

            # passo della griglia
            cur_dt += timedelta(minutes=SLOT_STEP_MIN)

    return slots


@app.post("/b/{slug}/book")
def book(slug: str, data: BookingIn, db: Session = Depends(get_db)):
    b = db.query(Barber).filter_by(slug=slug).first() or HTTPException(404, "Barbiere non trovato")
    if isinstance(b, HTTPException): raise b
    srv = db.query(Service).filter_by(id=data.service_id, barber_id=b.id).first()
    if not srv: raise HTTPException(404, "Servizio non trovato")
    start = time_from_str(data.start_time)
    end = (datetime.combine(data.day, start) + timedelta(minutes=srv.duration_min)).time()
    # collisioni?
    clash = db.query(Appointment).filter(
        Appointment.barber_id==b.id, Appointment.day==data.day,
        Appointment.status.in_(["booked","blocked","completed"]),
        and_(Appointment.start_time < end, Appointment.end_time > start)
    ).first()
    if clash: raise HTTPException(409, "Slot non più disponibile")
    ap = Appointment(barber_id=b.id, service_id=srv.id, customer_name=data.customer_name,
                     customer_phone=data.customer_phone, day=data.day, start_time=start,
                     end_time=end, status="booked", code=secrets.token_hex(4))
    db.add(ap); db.commit()
    return {"ok": True, "appointment_code": ap.code, "ics_url": f"/ics/{ap.code}.ics"}

# ---------- ENDPOINTS: Agenda barbiere & azioni ----------
@app.get("/barber/{slug}/today")
def barber_today(slug: str, day: Optional[date] = None, db: Session = Depends(get_db)):
    b = db.query(Barber).filter_by(slug=slug).first()
    if not b: raise HTTPException(404, "Barbiere non trovato")
    the_day = day or datetime.now().date()

    appts = db.query(Appointment).filter_by(barber_id=b.id, day=the_day)\
        .order_by(Appointment.start_time.asc()).all()

    out = []
    total_booked = 0.0
    total_completed = 0.0

    for a in appts:
        srv = db.query(Service).filter_by(id=a.service_id).first()
        price = srv.price if srv else None
        label = (srv.name if srv else "—") if a.status!="blocked" else "Slot bloccato"

        if price:
            if a.status == "booked":
                total_booked += float(price)
            elif a.status == "completed":
                total_completed += float(price)

        out.append({
            "id": a.id,
            "status": a.status,
            "start": a.start_time.strftime("%H:%M"),
            "end": a.end_time.strftime("%H:%M"),
            "customer_name": a.customer_name,
            "customer_phone": a.customer_phone,
            "service_name": label,
            "price": price,
            "code": a.code
        })

    return {
        "barber": b.name,
        "day": str(the_day),
        "address": {"street": b.street, "city": b.city, "location": b.location},
        "totals": {"booked": round(total_booked, 2), "completed": round(total_completed, 2)},
        "appointments": out
    }


@app.post("/barber/{slug}/complete/{appointment_id}")
def complete_appointment(slug: str, appointment_id: int, db: Session = Depends(get_db)):
    b = db.query(Barber).filter_by(slug=slug).first()
    if not b: raise HTTPException(404, "Barbiere non trovato")
    ap = db.query(Appointment).filter_by(barber_id=b.id, id=appointment_id).first()
    if not ap: raise HTTPException(404, "Prenotazione non trovata")
    ap.status = "completed"; db.commit(); return {"ok": True}

@app.post("/barber/{slug}/cancel/{appointment_id}")
def cancel_appointment(slug: str, appointment_id: int, db: Session = Depends(get_db)):
    b = db.query(Barber).filter_by(slug=slug).first()
    if not b: raise HTTPException(404, "Barbiere non trovato")
    ap = db.query(Appointment).filter_by(barber_id=b.id, id=appointment_id).first()
    if not ap: raise HTTPException(404, "Prenotazione non trovata")
    ap.status = "cancelled"; db.commit(); return {"ok": True}

@app.post("/barber/{slug}/block")
def block_slot(slug: str, data: BlockIn, db: Session = Depends(get_db)):
    b = db.query(Barber).filter_by(slug=slug).first()
    if not b: raise HTTPException(404, "Barbiere non trovato")
    block_srv = ensure_block_service(db, b.id)
    start = time_from_str(data.start_time)
    end = (datetime.combine(data.day, start) + timedelta(minutes=data.duration_min)).time()
    clash = db.query(Appointment).filter(
        Appointment.barber_id==b.id, Appointment.day==data.day,
        Appointment.status.in_(["booked","blocked","completed"]),
        and_(Appointment.start_time < end, Appointment.end_time > start)
    ).first()
    if clash: raise HTTPException(409, "C'è già qualcosa in quell'orario")
    ap = Appointment(barber_id=b.id, service_id=block_srv.id, customer_name="BLOCCO",
                     customer_phone="-", day=data.day, start_time=start, end_time=end,
                     status="blocked", code=secrets.token_hex(3))
    db.add(ap); db.commit(); return {"ok": True}

# ---------- Pagine HTML (cliente e barbiere) ----------
@app.get("/b/{slug}", response_class=HTMLResponse)
def booking_page(slug: str, request: Request, db: Session = Depends(get_db)):
    b = db.query(Barber).filter_by(slug=slug).first()
    if not b: raise HTTPException(404, "Barbiere non trovato")
    template = env.get_template("booking.html")
    return template.render(slug=slug, barber_name=b.name)

@app.get("/barber/{slug}/today-ui", response_class=HTMLResponse)
def agenda_page(slug: str, request: Request, db: Session = Depends(get_db)):
    b = db.query(Barber).filter_by(slug=slug).first()
    if not b: raise HTTPException(404, "Barbiere non trovato")
    template = env.get_template("agenda.html")
    return template.render(slug=slug, barber_name=b.name)

# ---------- Cal (.ics) per calendario ----------
@app.get("/ics/{code}.ics")
def ics_file(code: str, db: Session = Depends(get_db)):
    ap = db.query(Appointment).filter_by(code=code).first()
    if not ap: raise HTTPException(404, "Prenotazione non trovata")
    dtstart = f"{ap.day.strftime('%Y%m%d')}T{ap.start_time.strftime('%H%M%S')}"
    dtend   = f"{ap.day.strftime('%Y%m%d')}T{ap.end_time.strftime('%H%M%S')}"
    summary = f"Appuntamento — {ap.customer_name}"
    ics = f"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//BarberBook//IT
BEGIN:VEVENT
UID:{ap.code}
DTSTAMP:{datetime.utcnow().strftime('%Y%m%dT%H%M%SZ')}
DTSTART:{dtstart}
DTEND:{dtend}
SUMMARY:{summary}
END:VEVENT
END:VCALENDAR
""".replace("\n", "\r\n")
    return Response(content=ics, media_type="text/calendar; charset=utf-8")

