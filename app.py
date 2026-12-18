import argparse
import getpass
import hashlib
import hmac
import os
import secrets
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Generator

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from dotenv import load_dotenv
from sqlalchemy import (
    Boolean,
    Date,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    delete,
    func,
    inspect,
    or_,
    select,
    text,
    true,
    update,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker
from starlette.middleware.sessions import SessionMiddleware


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env.local")
load_dotenv(BASE_DIR / ".env")
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR / 'rapport.db'}")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {},
    pool_pre_ping=True,
)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class Technician(Base):
    __tablename__ = "technicians"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    active: Mapped[bool] = mapped_column(default=True)
    interventions: Mapped[list["Intervention"]] = relationship(
        back_populates="technician",
        foreign_keys="Intervention.technician_id",
    )


class Material(Base):
    __tablename__ = "materials"

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(160), unique=True)
    unit: Mapped[str] = mapped_column(String(40))
    stock: Mapped[int] = mapped_column(Integer, default=0)


class Administrator(Base):
    __tablename__ = "administrators"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    password_hash: Mapped[str] = mapped_column(String(256))


class TechnicianCredential(Base):
    __tablename__ = "technician_credentials"

    technician_id: Mapped[int] = mapped_column(ForeignKey("technicians.id"), primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    session_version: Mapped[int] = mapped_column(Integer, default=1)
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true()
    )


class Intervention(Base):
    __tablename__ = "interventions"

    id: Mapped[int] = mapped_column(primary_key=True)
    technician_id: Mapped[int] = mapped_column(ForeignKey("technicians.id"))
    assisting_technician_id: Mapped[int | None] = mapped_column(
        ForeignKey("technicians.id"), nullable=True
    )
    date: Mapped[date] = mapped_column(Date)
    site: Mapped[str] = mapped_column(String(200))
    comment: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=datetime.now)
    technician: Mapped[Technician] = relationship(
        back_populates="interventions",
        foreign_keys=[technician_id],
    )
    assisting_technician: Mapped[Technician | None] = relationship(
        foreign_keys=[assisting_technician_id]
    )
    consumptions: Mapped[list["Consumption"]] = relationship(
        back_populates="intervention", cascade="all, delete-orphan"
    )


class PanneSignalement(Base):
    __tablename__ = "panne_signalements"

    id: Mapped[int] = mapped_column(primary_key=True)
    reporter_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    reporter_phone: Mapped[str] = mapped_column(String(40), default="")
    client_phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    site: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    tracking_token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    created_at: Mapped[datetime] = mapped_column(default=datetime.now)
    claimed_by_technician_id: Mapped[int | None] = mapped_column(
        ForeignKey("technicians.id"), nullable=True
    )
    resolved_intervention_id: Mapped[int | None] = mapped_column(
        ForeignKey("interventions.id"), nullable=True
    )
    claimed_by: Mapped[Technician | None] = relationship()
    resolved_intervention: Mapped[Intervention | None] = relationship()


class Consumption(Base):
    __tablename__ = "consumptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    intervention_id: Mapped[int] = mapped_column(ForeignKey("interventions.id"))
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    intervention: Mapped[Intervention] = relationship(back_populates="consumptions")
    material: Mapped[Material] = relationship()


class StockMovement(Base):
    __tablename__ = "stock_movements"

    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"))
    movement_type: Mapped[str] = mapped_column(String(30))
    quantity_delta: Mapped[int] = mapped_column(Integer)
    effective_date: Mapped[date] = mapped_column(Date)
    intervention_id: Mapped[int | None] = mapped_column(
        ForeignKey("interventions.id"), nullable=True
    )
    material: Mapped[Material] = relationship()


class StockLedgerStart(Base):
    __tablename__ = "stock_ledger_start"

    id: Mapped[int] = mapped_column(primary_key=True)
    started_on: Mapped[date] = mapped_column(Date)


class MonthlyReport(Base):
    __tablename__ = "monthly_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    year: Mapped[int] = mapped_column(Integer)
    month: Mapped[int] = mapped_column(Integer)
    manager_comment: Mapped[str] = mapped_column(Text, default="")


def ensure_schema() -> None:
    Base.metadata.create_all(engine)
    if engine.dialect.name == "postgresql":
        with engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE technician_credentials "
                    "ADD COLUMN IF NOT EXISTS must_change_password "
                    "BOOLEAN NOT NULL DEFAULT TRUE"
                )
            )
            connection.execute(
                text(
                    "ALTER TABLE interventions "
                    "ADD COLUMN IF NOT EXISTS assisting_technician_id "
                    "INTEGER REFERENCES technicians(id)"
                )
            )
            connection.execute(
                text(
                    "ALTER TABLE panne_signalements "
                    "ADD COLUMN IF NOT EXISTS client_phone VARCHAR(40)"
                )
            )
    elif engine.dialect.name == "sqlite":
        columns = {
            column["name"]
            for column in inspect(engine).get_columns("technician_credentials")
        }
        if "must_change_password" not in columns:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE technician_credentials "
                        "ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT TRUE"
                    )
                )
        intervention_columns = {
            column["name"]
            for column in inspect(engine).get_columns("interventions")
        }
        if "assisting_technician_id" not in intervention_columns:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE interventions "
                        "ADD COLUMN assisting_technician_id INTEGER "
                        "REFERENCES technicians(id)"
                    )
                )
        signalement_columns = {
            column["name"]
            for column in inspect(engine).get_columns("panne_signalements")
        }
        if "client_phone" not in signalement_columns:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE panne_signalements "
                        "ADD COLUMN client_phone VARCHAR(40)"
                    )
                )
    else:
        raise RuntimeError(f"Database dialect not supported: {engine.dialect.name}")
    with SessionLocal.begin() as db:
        tracking = db.get(StockLedgerStart, 1)
        if tracking is None:
            tracking = StockLedgerStart(id=1, started_on=date.today())
            db.add(tracking)
            for material in db.scalars(select(Material)).all():
                db.add(
                    StockMovement(
                        material_id=material.id,
                        movement_type="baseline",
                        quantity_delta=material.stock,
                        effective_date=tracking.started_on,
                    )
                )


ensure_schema()

app = FastAPI(title="Rapport d'interventions")
app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("SESSION_SECRET", secrets.token_urlsafe(32)),
    same_site="lax",
    https_only=os.getenv("COOKIE_HTTPS_ONLY", "0") == "1",
)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf_token"] = token
    return token


def check_csrf(request: Request, submitted: str) -> None:
    expected = request.session.get("csrf_token", "")
    if not expected or not hmac.compare_digest(expected, submitted):
        raise HTTPException(status_code=403, detail="Formulaire expiré. Rechargez la page.")


def require_admin(request: Request, db: Session) -> Administrator:
    admin_id = request.session.get("admin_id")
    admin = db.get(Administrator, admin_id) if admin_id else None
    if not admin:
        raise HTTPException(status_code=303, headers={"Location": "/admin/login"})
    return admin


def require_technician(
    request: Request,
    db: Session,
    allow_password_change: bool = False,
) -> Technician:
    technician_id = request.session.get("technician_id")
    technician = db.get(Technician, technician_id) if technician_id else None
    credential = (
        db.get(TechnicianCredential, technician_id) if technician_id else None
    )
    if (
        not technician
        or not technician.active
        or not credential
        or credential.session_version != request.session.get("technician_session_version")
    ):
        request.session.pop("technician_id", None)
        request.session.pop("technician_session_version", None)
        raise HTTPException(
            status_code=303,
            headers={"Location": "/techniciens/connexion"},
        )
    if credential.must_change_password and not allow_password_change:
        raise HTTPException(
            status_code=303,
            headers={"Location": "/techniciens/mot-de-passe"},
        )
    return technician


def render(request: Request, template: str, **context: object) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name=template,
        context={"csrf_token": csrf_token(request), **context},
    )


def month_bounds(year: int, month: int) -> tuple[date, date]:
    start = date(year, month, 1)
    end = date(year + (month == 12), 1 if month == 12 else month + 1, 1)
    return start, end


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt_hex, digest_hex = stored_hash.split(":", 1)
        digest = hashlib.scrypt(
            password.encode("utf-8"), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


@app.get("/", include_in_schema=False)
def home(request: Request) -> RedirectResponse:
    if request.session.get("admin_id"):
        destination = "/admin"
    elif request.session.get("technician_id"):
        destination = "/techniciens/signalements"
    else:
        destination = "/signalements/nouveau"
    return RedirectResponse(destination, status_code=303)


@app.get("/health", include_in_schema=False)
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/signalements/nouveau", response_class=HTMLResponse)
def new_signalement(request: Request) -> HTMLResponse:
    return render(request, "signalement_form.html")


@app.post("/signalements")
def create_signalement(
    request: Request,
    token: str = Form(...),
    reporter_name: str = Form(""),
    client_phone: str = Form(...),
    site: str = Form(...),
    description: str = Form(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    check_csrf(request, token)
    reporter_name = reporter_name.strip() or None
    client_phone = client_phone.strip()
    site = site.strip()
    description = description.strip()
    if not client_phone or not site or not description:
        raise HTTPException(
            status_code=400,
            detail="Le téléphone du client, le site et la description sont obligatoires.",
        )
    if (
        (reporter_name is not None and len(reporter_name) > 120)
        or len(client_phone) > 40
        or len(site) > 200
        or len(description) > 5000
    ):
        raise HTTPException(status_code=400, detail="Un des champs est trop long.")

    tracking_token = secrets.token_urlsafe(32)
    with db.begin():
        db.add(
            PanneSignalement(
                reporter_name=reporter_name,
                client_phone=client_phone,
                site=site,
                description=description,
                tracking_token_hash=hashlib.sha256(
                    tracking_token.encode("utf-8")
                ).hexdigest(),
            )
        )
    return RedirectResponse(
        f"/signalements/suivi/{tracking_token}?nouveau=1", status_code=303
    )


@app.get("/signalements/suivi/{tracking_token}", response_class=HTMLResponse)
def signalement_tracking(
    request: Request, tracking_token: str, db: Session = Depends(get_db)
) -> HTMLResponse:
    token_hash = hashlib.sha256(tracking_token.encode("utf-8")).hexdigest()
    signalement = db.scalar(
        select(PanneSignalement).where(
            PanneSignalement.tracking_token_hash == token_hash
        )
    )
    if signalement is None:
        raise HTTPException(status_code=404, detail="Signalement introuvable.")
    status_labels = {
        "pending": "En attente de prise en charge",
        "in_progress": "En cours de résolution",
        "resolved": "Résolue",
    }
    return render(
        request,
        "signalement_tracking.html",
        signalement=signalement,
        status_label=status_labels[signalement.status],
    )


@app.get("/techniciens/signalements", response_class=HTMLResponse)
def technician_signalements(
    request: Request, db: Session = Depends(get_db)
) -> HTMLResponse:
    require_technician(request, db)
    signalements = db.scalars(
        select(PanneSignalement)
        .where(PanneSignalement.status != "resolved")
        .order_by(PanneSignalement.created_at, PanneSignalement.id)
    ).all()
    return render(request, "technician_signalements.html", signalements=signalements)


@app.post("/techniciens/signalements/{signalement_id}/prendre-en-charge")
def claim_signalement(
    request: Request,
    signalement_id: int,
    token: str = Form(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    with db.begin():
        technician = require_technician(request, db)
        check_csrf(request, token)
        signalement = db.scalar(
            select(PanneSignalement)
            .where(PanneSignalement.id == signalement_id)
            .with_for_update()
        )
        if signalement is None:
            raise HTTPException(status_code=404, detail="Signalement introuvable.")
        if signalement.status != "pending":
            raise HTTPException(
                status_code=409,
                detail="Ce signalement a déjà été pris en charge ou résolu.",
            )
        signalement.status = "in_progress"
        signalement.claimed_by_technician_id = technician.id
    return RedirectResponse("/techniciens/signalements", status_code=303)


@app.get("/interventions/nouvelle", response_class=HTMLResponse)
def new_intervention(
    request: Request,
    signalement_id: int | None = None,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    technician = require_technician(request, db)
    signalement = None
    if signalement_id is not None:
        signalement = db.scalar(
            select(PanneSignalement).where(
                PanneSignalement.id == signalement_id,
                PanneSignalement.status == "in_progress",
                PanneSignalement.claimed_by_technician_id == technician.id,
            )
        )
        if signalement is None:
            raise HTTPException(
                status_code=404,
                detail="Signalement introuvable ou non attribué à votre compte.",
            )
    materials = db.scalars(select(Material).order_by(Material.label)).all()
    assisting_technicians = db.scalars(
        select(Technician)
        .where(Technician.active.is_(True), Technician.id != technician.id)
        .order_by(Technician.name)
    ).all()
    return render(
        request,
        "intervention_form.html",
        technician=technician,
        materials=materials,
        assisting_technicians=assisting_technicians,
        today=date.today().isoformat(),
        error=request.query_params.get("erreur"),
        saved=None,
        signalement=signalement,
    )


@app.post("/interventions")
def save_intervention(
    request: Request,
    token: str = Form(...),
    intervention_date: str = Form(...),
    site: str = Form(...),
    comment: str = Form(...),
    signalement_id: int | None = Form(None),
    assisting_technician_id: int | None = Form(None),
    material_ids: list[int] = Form(default=[]),
    quantities: list[int] = Form(default=[]),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    with db.begin():
        technician = require_technician(request, db)
        check_csrf(request, token)
        if len(material_ids) != len(quantities):
            raise HTTPException(status_code=400, detail="Lignes de matériel invalides.")
        try:
            parsed_date = date.fromisoformat(intervention_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="La date saisie est invalide.")
        site, comment = site.strip(), comment.strip()
        if not site or not comment:
            raise HTTPException(
                status_code=400,
                detail="Le site et le commentaire sont obligatoires.",
            )
        signalement = None
        if signalement_id is not None:
            signalement = db.scalar(
                select(PanneSignalement)
                .where(
                    PanneSignalement.id == signalement_id,
                    PanneSignalement.status == "in_progress",
                    PanneSignalement.claimed_by_technician_id == technician.id,
                )
                .with_for_update()
            )
            if signalement is None:
                raise HTTPException(
                    status_code=409,
                    detail="Ce signalement n’est plus disponible pour votre compte.",
                )
        if any(quantity < 0 for quantity in quantities):
            raise HTTPException(
                status_code=400,
                detail="Les quantités ne peuvent pas être négatives.",
            )
        if assisting_technician_id is not None:
            if assisting_technician_id == technician.id:
                raise HTTPException(
                    status_code=400,
                    detail="Le technicien assistant doit être une autre personne.",
                )
            assistant = db.scalar(
                select(Technician).where(
                    Technician.id == assisting_technician_id,
                    Technician.active.is_(True),
                )
            )
            if assistant is None:
                raise HTTPException(
                    status_code=400,
                    detail="Le technicien assistant sélectionné est introuvable ou inactif.",
                )

        requested: dict[int, int] = {}
        for material_id, quantity in zip(material_ids, quantities):
            requested[material_id] = requested.get(material_id, 0) + quantity

        intervention = Intervention(
            technician_id=technician.id,
            assisting_technician_id=assisting_technician_id,
            date=parsed_date,
            site=site,
            comment=comment,
        )
        db.add(intervention)
        db.flush()
        if signalement is not None:
            signalement.status = "resolved"
            signalement.resolved_intervention_id = intervention.id
        for material_id, quantity in requested.items():
            if quantity == 0:
                continue
            result = db.execute(
                update(Material)
                .where(Material.id == material_id, Material.stock >= quantity)
                .values(stock=Material.stock - quantity)
            )
            if result.rowcount != 1:
                material = db.get(Material, material_id)
                if material is None:
                    detail = "Matériel inconnu. Aucune intervention n’a été enregistrée."
                else:
                    detail = (
                        f"Stock insuffisant pour {material.label} : "
                        f"{material.stock} {material.unit} disponible(s). "
                        "Aucune intervention n’a été enregistrée."
                    )
                raise HTTPException(
                    status_code=400,
                    detail=detail,
                )
            db.add(
                Consumption(
                    intervention_id=intervention.id,
                    material_id=material_id,
                    quantity=quantity,
                )
            )
            db.add(
                StockMovement(
                    material_id=material_id,
                    movement_type="consumption",
                    quantity_delta=-quantity,
                    effective_date=date.today(),
                    intervention_id=intervention.id,
                )
            )
        intervention_id = intervention.id
    return RedirectResponse(f"/interventions/confirmation/{intervention_id}", status_code=303)


def intervention_edit_deadline(intervention: Intervention) -> datetime:
    return intervention.created_at + timedelta(hours=48)


def editable_intervention(
    request: Request,
    db: Session,
    intervention_id: int,
) -> tuple[Technician, Intervention]:
    technician = require_technician(request, db)
    intervention = db.scalar(
        select(Intervention).where(
            Intervention.id == intervention_id,
            Intervention.technician_id == technician.id,
        ).with_for_update()
    )
    if intervention is None:
        raise HTTPException(status_code=404, detail="Intervention introuvable.")
    if datetime.now() > intervention_edit_deadline(intervention):
        raise HTTPException(
            status_code=403,
            detail="Le délai de modification de 48 heures est expiré.",
        )
    return technician, intervention


@app.get("/techniciens/interventions", response_class=HTMLResponse)
def technician_interventions(
    request: Request, db: Session = Depends(get_db)
) -> HTMLResponse:
    technician = require_technician(request, db)
    interventions = db.scalars(
        select(Intervention)
        .where(Intervention.technician_id == technician.id)
        .order_by(Intervention.created_at.desc(), Intervention.id.desc())
    ).all()
    deadlines = {
        intervention.id: intervention_edit_deadline(intervention)
        for intervention in interventions
    }
    return render(
        request,
        "technician_interventions.html",
        interventions=interventions,
        deadlines=deadlines,
        now=datetime.now(),
    )


@app.get(
    "/techniciens/interventions/{intervention_id}/modifier",
    response_class=HTMLResponse,
)
def edit_intervention_page(
    request: Request,
    intervention_id: int,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    technician, intervention = editable_intervention(request, db, intervention_id)
    materials = db.scalars(select(Material).order_by(Material.label)).all()
    assisting_technicians = db.scalars(
        select(Technician)
        .where(
            Technician.id != technician.id,
            (
                Technician.active.is_(True)
                | (Technician.id == intervention.assisting_technician_id)
            ),
        )
        .order_by(Technician.name)
    ).all()
    quantities = {
        consumption.material_id: consumption.quantity
        for consumption in intervention.consumptions
    }
    return render(
        request,
        "intervention_edit.html",
        intervention=intervention,
        materials=materials,
        quantities=quantities,
        assisting_technicians=assisting_technicians,
        deadline=intervention_edit_deadline(intervention),
        error=request.query_params.get("erreur"),
    )


@app.post("/techniciens/interventions/{intervention_id}/modifier")
def edit_intervention(
    request: Request,
    intervention_id: int,
    token: str = Form(...),
    intervention_date: str = Form(...),
    site: str = Form(...),
    comment: str = Form(...),
    assisting_technician_id: int | None = Form(None),
    material_ids: list[int] = Form(default=[]),
    quantities: list[int] = Form(default=[]),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    with db.begin():
        technician, intervention = editable_intervention(
            request, db, intervention_id
        )
        check_csrf(request, token)
        if len(material_ids) != len(quantities):
            raise HTTPException(status_code=400, detail="Lignes de matériel invalides.")
        try:
            parsed_date = date.fromisoformat(intervention_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="La date saisie est invalide.")
        site, comment = site.strip(), comment.strip()
        if not site or not comment:
            raise HTTPException(
                status_code=400,
                detail="Le site et le commentaire sont obligatoires.",
            )
        if any(quantity < 0 for quantity in quantities):
            raise HTTPException(
                status_code=400,
                detail="Les quantités ne peuvent pas être négatives.",
            )
        if assisting_technician_id is not None:
            if assisting_technician_id == technician.id:
                raise HTTPException(
                    status_code=400,
                    detail="Le technicien assistant doit être une autre personne.",
                )
            assistant = db.scalar(
                select(Technician).where(
                    Technician.id == assisting_technician_id,
                    (
                        Technician.active.is_(True)
                        | (Technician.id == intervention.assisting_technician_id)
                    ),
                )
            )
            if assistant is None:
                raise HTTPException(
                    status_code=400,
                    detail="Le technicien assistant sélectionné est introuvable ou inactif.",
                )

        requested: dict[int, int] = {}
        for material_id, quantity in zip(material_ids, quantities):
            requested[material_id] = requested.get(material_id, 0) + quantity
        previous = {
            consumption.material_id: consumption.quantity
            for consumption in intervention.consumptions
        }
        for material_id in set(previous) | set(requested):
            old_quantity = previous.get(material_id, 0)
            new_quantity = requested.get(material_id, 0)
            if old_quantity == new_quantity:
                continue
            result = db.execute(
                update(Material)
                .where(
                    Material.id == material_id,
                    Material.stock + old_quantity >= new_quantity,
                )
                .values(stock=Material.stock + old_quantity - new_quantity)
            )
            if result.rowcount != 1:
                material = db.get(Material, material_id)
                if material is None:
                    detail = "Matériel inconnu. Aucune modification n’a été enregistrée."
                else:
                    available = material.stock + old_quantity
                    detail = (
                        f"Stock insuffisant pour {material.label} : "
                        f"{available} {material.unit} disponible(s). "
                        "Aucune modification n’a été enregistrée."
                    )
                raise HTTPException(status_code=400, detail=detail)
            db.add(
                StockMovement(
                    material_id=material_id,
                    movement_type="adjustment",
                    quantity_delta=old_quantity - new_quantity,
                    effective_date=date.today(),
                    intervention_id=intervention.id,
                )
            )

        db.execute(
            delete(Consumption).where(
                Consumption.intervention_id == intervention.id
            )
        )
        for material_id, quantity in requested.items():
            if quantity:
                db.add(
                    Consumption(
                        intervention_id=intervention.id,
                        material_id=material_id,
                        quantity=quantity,
                    )
                )
        intervention.date = parsed_date
        intervention.site = site
        intervention.comment = comment
        intervention.assisting_technician_id = assisting_technician_id
    return RedirectResponse("/techniciens/interventions", status_code=303)


@app.get("/interventions/confirmation/{intervention_id}", response_class=HTMLResponse)
def intervention_confirmation(
    request: Request, intervention_id: int, db: Session = Depends(get_db)
) -> HTMLResponse:
    intervention = db.get(Intervention, intervention_id)
    if not intervention:
        raise HTTPException(status_code=404, detail="Intervention introuvable.")
    if request.session.get("admin_id"):
        require_admin(request, db)
    else:
        technician = require_technician(request, db)
        if intervention.technician_id != technician.id:
            raise HTTPException(status_code=403, detail="Cette fiche ne vous appartient pas.")
    return render(request, "confirmation.html", intervention=intervention)


@app.get("/admin/login", response_class=HTMLResponse)
def login_page(request: Request) -> HTMLResponse:
    return render(request, "login.html", error=request.query_params.get("erreur"))


@app.post("/admin/login")
def login(
    request: Request,
    token: str = Form(...),
    username: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    check_csrf(request, token)
    admin = db.scalar(select(Administrator).where(Administrator.username == username.strip()))
    if not admin or not verify_password(password, admin.password_hash):
        return RedirectResponse("/admin/login?erreur=Identifiants%20incorrects", status_code=303)
    request.session.clear()
    request.session["admin_id"] = admin.id
    return RedirectResponse("/admin", status_code=303)


@app.get("/techniciens/connexion", response_class=HTMLResponse)
def technician_login_page(request: Request) -> Response:
    if request.session.get("technician_id"):
        return RedirectResponse("/interventions/nouvelle", status_code=303)
    return render(
        request,
        "technician_login.html",
        error=request.query_params.get("erreur"),
    )


@app.post("/techniciens/connexion")
def technician_login(
    request: Request,
    token: str = Form(...),
    username: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    check_csrf(request, token)
    credential = db.scalar(
        select(TechnicianCredential).where(
            TechnicianCredential.username == username.strip().lower()
        )
    )
    technician = db.get(Technician, credential.technician_id) if credential else None
    if (
        not credential
        or not technician
        or not technician.active
        or not verify_password(password, credential.password_hash)
    ):
        return RedirectResponse(
            "/techniciens/connexion?erreur=Identifiant%20ou%20mot%20de%20passe%20incorrect",
            status_code=303,
        )
    request.session.clear()
    request.session["technician_id"] = technician.id
    request.session["technician_session_version"] = credential.session_version
    return RedirectResponse("/interventions/nouvelle", status_code=303)


@app.post("/admin/deconnexion")
def logout(request: Request, token: str = Form(...)) -> RedirectResponse:
    check_csrf(request, token)
    request.session.clear()
    return RedirectResponse("/admin/login", status_code=303)


@app.post("/techniciens/deconnexion")
def technician_logout(request: Request, token: str = Form(...)) -> RedirectResponse:
    check_csrf(request, token)
    request.session.clear()
    return RedirectResponse("/techniciens/connexion", status_code=303)


@app.get("/techniciens/mot-de-passe", response_class=HTMLResponse)
def technician_password_page(
    request: Request, db: Session = Depends(get_db)
) -> HTMLResponse:
    technician = require_technician(request, db, allow_password_change=True)
    credential = db.get(TechnicianCredential, technician.id)
    return render(
        request,
        "technician_password.html",
        technician=technician,
        required=credential.must_change_password,
        error=request.query_params.get("erreur"),
    )


@app.get("/techniciens/profil", response_class=HTMLResponse)
def technician_profile(
    request: Request, db: Session = Depends(get_db)
) -> HTMLResponse:
    technician = require_technician(request, db)
    credential = db.get(TechnicianCredential, technician.id)
    return render(
        request,
        "technician_profile.html",
        technician=technician,
        credential=credential,
    )


@app.post("/techniciens/mot-de-passe")
def technician_change_password(
    request: Request,
    token: str = Form(...),
    current_password: str = Form(...),
    new_password: str = Form(...),
    password_confirmation: str = Form(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    technician = require_technician(request, db, allow_password_change=True)
    check_csrf(request, token)
    credential = db.get(TechnicianCredential, technician.id)
    if not verify_password(current_password, credential.password_hash):
        return RedirectResponse(
            "/techniciens/mot-de-passe?erreur=Mot%20de%20passe%20actuel%20incorrect",
            status_code=303,
        )
    if len(new_password) < 12:
        raise HTTPException(
            status_code=400,
            detail="Le nouveau mot de passe doit contenir au moins 12 caractères.",
        )
    if new_password != password_confirmation:
        raise HTTPException(status_code=400, detail="Les mots de passe ne correspondent pas.")
    if new_password == current_password:
        raise HTTPException(
            status_code=400,
            detail="Choisissez un mot de passe différent du mot de passe provisoire.",
        )
    credential.password_hash = hash_password(new_password)
    credential.must_change_password = False
    credential.session_version += 1
    db.commit()
    request.session["technician_session_version"] = credential.session_version
    return RedirectResponse("/interventions/nouvelle", status_code=303)


@app.get("/admin", response_class=HTMLResponse)
def admin_home(
    request: Request, db: Session = Depends(get_db)
) -> HTMLResponse:
    require_admin(request, db)
    today = date.today()
    month_start, next_month = month_bounds(today.year, today.month)
    recent = db.scalars(
        select(Intervention)
        .order_by(Intervention.date.desc(), Intervention.id.desc())
        .limit(6)
    ).all()
    recent_signalements = db.scalars(
        select(PanneSignalement)
        .order_by(PanneSignalement.created_at.desc(), PanneSignalement.id.desc())
        .limit(6)
    ).all()
    metrics = {
        "pending_signalements": db.scalar(
            select(func.count(PanneSignalement.id)).where(
                PanneSignalement.status == "pending"
            )
        )
        or 0,
        "in_progress_signalements": db.scalar(
            select(func.count(PanneSignalement.id)).where(
                PanneSignalement.status == "in_progress"
            )
        )
        or 0,
        "interventions_this_month": db.scalar(
            select(func.count(Intervention.id)).where(
                Intervention.date >= month_start,
                Intervention.date < next_month,
            )
        )
        or 0,
        "empty_materials": db.scalar(
            select(func.count(Material.id)).where(Material.stock == 0)
        )
        or 0,
    }
    return render(
        request,
        "admin.html",
        recent=recent,
        recent_signalements=recent_signalements,
        status_labels={
            "pending": "En attente",
            "in_progress": "En cours",
            "resolved": "Résolue",
        },
        metrics=metrics,
        current_month=f"{today.month:02d}/{today.year}",
    )


@app.get("/admin/signalements", response_class=HTMLResponse)
def admin_signalements(
    request: Request, db: Session = Depends(get_db)
) -> HTMLResponse:
    require_admin(request, db)
    signalements = db.scalars(
        select(PanneSignalement).order_by(
            PanneSignalement.created_at.desc(), PanneSignalement.id.desc()
        )
    ).all()
    status_labels = {
        "pending": "En attente",
        "in_progress": "En cours",
        "resolved": "Résolue",
    }
    return render(
        request,
        "admin_signalements.html",
        signalements=signalements,
        status_labels=status_labels,
        message=(
            "Le signalement a été modifié."
            if request.query_params.get("modifie")
            else "Le signalement a été supprimé."
            if request.query_params.get("supprime")
            else None
        ),
    )


@app.get(
    "/admin/signalements/{signalement_id}/modifier",
    response_class=HTMLResponse,
)
def admin_edit_signalement_page(
    request: Request,
    signalement_id: int,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    require_admin(request, db)
    signalement = db.get(PanneSignalement, signalement_id)
    if signalement is None:
        raise HTTPException(status_code=404, detail="Signalement introuvable.")
    return render(request, "admin_signalement_edit.html", signalement=signalement)


@app.post("/admin/signalements/{signalement_id}/modifier")
def admin_edit_signalement(
    request: Request,
    signalement_id: int,
    token: str = Form(...),
    reporter_name: str = Form(""),
    client_phone: str = Form(""),
    site: str = Form(...),
    description: str = Form(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    with db.begin():
        require_admin(request, db)
        check_csrf(request, token)
        signalement = db.get(PanneSignalement, signalement_id)
        if signalement is None:
            raise HTTPException(status_code=404, detail="Signalement introuvable.")
        reporter_name = reporter_name.strip() or None
        client_phone = client_phone.strip() or None
        site = site.strip()
        description = description.strip()
        if not site or not description:
            raise HTTPException(
                status_code=400,
                detail="Le client / site et la description sont obligatoires.",
            )
        if (
            (reporter_name is not None and len(reporter_name) > 120)
            or (client_phone is not None and len(client_phone) > 40)
            or len(site) > 200
            or len(description) > 5000
        ):
            raise HTTPException(status_code=400, detail="Un des champs est trop long.")
        signalement.reporter_name = reporter_name
        signalement.client_phone = client_phone
        signalement.site = site
        signalement.description = description
    return RedirectResponse("/admin/signalements?modifie=1", status_code=303)


@app.post("/admin/signalements/{signalement_id}/supprimer")
def admin_delete_signalement(
    request: Request,
    signalement_id: int,
    token: str = Form(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    with db.begin():
        require_admin(request, db)
        check_csrf(request, token)
        signalement = db.get(PanneSignalement, signalement_id)
        if signalement is None:
            raise HTTPException(status_code=404, detail="Signalement introuvable.")
        db.delete(signalement)
    return RedirectResponse("/admin/signalements?supprime=1", status_code=303)


@app.get("/admin/rapport", response_class=HTMLResponse)
def monthly_report(
    request: Request,
    mois: int = date.today().month,
    annee: int = date.today().year,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    require_admin(request, db)
    return render(
        request,
        "report.html",
        **monthly_report_context(mois, annee, db),
        technician_view=False,
        print_disabled=False,
    )


@app.get("/techniciens/rapport", response_class=HTMLResponse)
def technician_monthly_report(
    request: Request,
    mois: int = date.today().month,
    annee: int = date.today().year,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    require_technician(request, db)
    return render(
        request,
        "report.html",
        **monthly_report_context(mois, annee, db),
        technician_view=True,
        print_disabled=True,
    )


def monthly_report_context(
    mois: int, annee: int, db: Session
) -> dict[str, object]:
    if not 1 <= mois <= 12 or not 2000 <= annee <= 2100:
        raise HTTPException(status_code=400, detail="Période invalide.")
    start, end = month_bounds(annee, mois)
    interventions = db.scalars(
        select(Intervention)
        .where(Intervention.date >= start, Intervention.date < end)
        .order_by(Intervention.date, Intervention.id)
    ).all()
    unresolved_signalements = db.scalars(
        select(PanneSignalement)
        .where(
            PanneSignalement.status != "resolved",
            PanneSignalement.created_at < datetime.combine(end, datetime.min.time()),
        )
        .order_by(PanneSignalement.created_at, PanneSignalement.id)
    ).all()
    report = db.scalar(
        select(MonthlyReport).where(
            MonthlyReport.year == annee, MonthlyReport.month == mois
        )
    )
    materials = db.scalars(select(Material).order_by(Material.label)).all()
    movements = db.scalars(
        select(StockMovement).where(StockMovement.effective_date < end)
    ).all()
    tracking = db.get(StockLedgerStart, 1)
    tracking_start = tracking.started_on if tracking else None
    stock_history_complete = tracking_start is not None and start >= tracking_start
    stock_reference_date = (
        tracking_start
        if tracking_start is not None and start < tracking_start < end
        else None
    )
    consumption_totals = dict(
        db.execute(
            select(Consumption.material_id, func.coalesce(func.sum(Consumption.quantity), 0))
            .join(Intervention, Intervention.id == Consumption.intervention_id)
            .where(Intervention.date >= start, Intervention.date < end)
            .group_by(Consumption.material_id)
        ).all()
    )
    totals = []
    for material in materials:
        material_movements = [
            movement
            for movement in movements
            if movement.material_id == material.id
        ]
        opening_stock = sum(
            movement.quantity_delta
            for movement in material_movements
            if movement.effective_date < start
            or (
                movement.effective_date == start
                and movement.movement_type == "baseline"
            )
        )
        reference_stock = (
            sum(
                movement.quantity_delta
                for movement in material_movements
                if movement.movement_type == "baseline"
                and movement.effective_date == stock_reference_date
            )
            if stock_reference_date is not None
            else None
        )
        period_movements = [
            movement
            for movement in material_movements
            if start <= movement.effective_date < end
            and movement.movement_type != "baseline"
        ]
        adjustments = sum(
            movement.quantity_delta
            for movement in period_movements
            if movement.movement_type != "consumption"
        )
        used = (
            sum(
                -movement.quantity_delta
                for movement in period_movements
                if movement.movement_type == "consumption"
            )
            if stock_history_complete
            else consumption_totals.get(material.id, 0)
        )
        totals.append(
            {
                "label": material.label,
                "unit": material.unit,
                "opening_stock": opening_stock if stock_history_complete else None,
                "reference_stock": reference_stock,
                "adjustments": adjustments,
                "used": used,
                "closing_stock": (
                    opening_stock + adjustments - used
                    if stock_history_complete
                    else (
                        reference_stock
                        + sum(
                            movement.quantity_delta
                            for movement in material_movements
                            if stock_reference_date is not None
                            and stock_reference_date <= movement.effective_date < end
                            and movement.movement_type != "baseline"
                        )
                        if stock_reference_date is not None
                        else None
                    )
                ),
            }
        )
    technician_totals = db.execute(
        select(Technician.name, func.count(func.distinct(Intervention.id)))
        .join(
            Intervention,
            or_(
                Intervention.technician_id == Technician.id,
                Intervention.assisting_technician_id == Technician.id,
            ),
        )
        .where(Intervention.date >= start, Intervention.date < end)
        .group_by(Technician.id)
        .order_by(Technician.name)
    ).all()
    return {
        "year": annee,
        "month": mois,
        "interventions": interventions,
        "unresolved_signalements": unresolved_signalements,
        "signalement_status_labels": {
            "pending": "En attente",
            "in_progress": "En cours de résolution",
        },
        "totals": totals,
        "stock_history_complete": stock_history_complete,
        "tracking_start": tracking_start,
        "stock_reference_date": stock_reference_date,
        "technician_totals": technician_totals,
        "manager_comment": report.manager_comment if report else "",
        "issued_at": datetime.now().strftime("%d/%m/%Y %H:%M"),
    }


@app.post("/admin/rapport/commentaire")
def save_report_comment(
    request: Request,
    token: str = Form(...),
    mois: int = Form(...),
    annee: int = Form(...),
    commentaire: str = Form(""),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    require_admin(request, db)
    check_csrf(request, token)
    if not 1 <= mois <= 12 or not 2000 <= annee <= 2100:
        raise HTTPException(status_code=400, detail="Période invalide.")
    report = db.scalar(
        select(MonthlyReport).where(
            MonthlyReport.year == annee, MonthlyReport.month == mois
        )
    )
    if report:
        report.manager_comment = commentaire.strip()
    else:
        db.add(
            MonthlyReport(year=annee, month=mois, manager_comment=commentaire.strip())
        )
    db.commit()
    return RedirectResponse(f"/admin/rapport?mois={mois}&annee={annee}", status_code=303)


@app.get("/admin/gestion", response_class=HTMLResponse)
def management(request: Request, db: Session = Depends(get_db)) -> HTMLResponse:
    require_admin(request, db)
    technicians = db.scalars(select(Technician).order_by(Technician.name)).all()
    credentials = {
        credential.technician_id: credential
        for credential in db.scalars(select(TechnicianCredential)).all()
    }
    materials = db.scalars(select(Material).order_by(Material.label)).all()
    return render(
        request,
        "management.html",
        technicians=technicians,
        credentials=credentials,
        materials=materials,
        message=request.query_params.get("message"),
    )


@app.post("/admin/techniciens")
def add_technician(
    request: Request,
    token: str = Form(...),
    name: str = Form(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    require_admin(request, db)
    check_csrf(request, token)
    name = name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Le nom du technicien est obligatoire.")
    if db.scalar(select(Technician).where(Technician.name == name)):
        raise HTTPException(status_code=400, detail="Ce technicien existe déjà.")
    db.add(Technician(name=name))
    db.commit()
    return RedirectResponse("/admin/gestion?message=Technicien%20ajouté", status_code=303)


@app.post("/admin/techniciens/{technician_id}/statut")
def toggle_technician(
    request: Request,
    technician_id: int,
    token: str = Form(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    require_admin(request, db)
    check_csrf(request, token)
    technician = db.get(Technician, technician_id)
    if not technician:
        raise HTTPException(status_code=404, detail="Technicien introuvable.")
    technician.active = not technician.active
    db.commit()
    return RedirectResponse("/admin/gestion", status_code=303)


@app.post("/admin/techniciens/{technician_id}/compte")
def save_technician_account(
    request: Request,
    technician_id: int,
    token: str = Form(...),
    username: str = Form(...),
    password: str = Form(...),
    password_confirmation: str = Form(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    require_admin(request, db)
    check_csrf(request, token)
    technician = db.get(Technician, technician_id)
    if not technician:
        raise HTTPException(status_code=404, detail="Technicien introuvable.")
    if not technician.active:
        raise HTTPException(status_code=400, detail="Réactivez le technicien avant de gérer son compte.")
    username = username.strip().lower()
    if not username or len(username) > 80:
        raise HTTPException(status_code=400, detail="Identifiant invalide.")
    if len(password) < 12:
        raise HTTPException(
            status_code=400,
            detail="Le mot de passe doit contenir au moins 12 caractères.",
        )
    if password != password_confirmation:
        raise HTTPException(status_code=400, detail="Les mots de passe ne correspondent pas.")
    other_account = db.scalar(
        select(TechnicianCredential).where(
            TechnicianCredential.username == username,
            TechnicianCredential.technician_id != technician_id,
        )
    )
    if other_account:
        raise HTTPException(status_code=400, detail="Cet identifiant est déjà utilisé.")
    credential = db.get(TechnicianCredential, technician_id)
    if credential:
        credential.username = username
        credential.password_hash = hash_password(password)
        credential.session_version += 1
        credential.must_change_password = True
    else:
        db.add(
            TechnicianCredential(
                technician_id=technician_id,
                username=username,
                password_hash=hash_password(password),
            )
        )
    db.commit()
    return RedirectResponse(
        "/admin/gestion?message=Acc%C3%A8s%20technicien%20enregistr%C3%A9",
        status_code=303,
    )


@app.post("/admin/materiels")
def add_material(
    request: Request,
    token: str = Form(...),
    label: str = Form(...),
    unit: str = Form(...),
    stock: int = Form(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    require_admin(request, db)
    check_csrf(request, token)
    label, unit = label.strip(), unit.strip()
    if not label or not unit or stock < 0:
        raise HTTPException(status_code=400, detail="Libellé, unité et stock valide requis.")
    if db.scalar(select(Material).where(Material.label == label)):
        raise HTTPException(status_code=400, detail="Ce matériel existe déjà.")
    material = Material(label=label, unit=unit, stock=stock)
    db.add(material)
    db.flush()
    db.add(
        StockMovement(
            material_id=material.id,
            movement_type="adjustment",
            quantity_delta=stock,
            effective_date=date.today(),
        )
    )
    db.commit()
    return RedirectResponse("/admin/gestion?message=Matériel%20ajouté", status_code=303)


@app.post("/admin/materiels/{material_id}/stock")
def set_stock(
    request: Request,
    material_id: int,
    token: str = Form(...),
    stock: int = Form(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    require_admin(request, db)
    check_csrf(request, token)
    if stock < 0:
        raise HTTPException(status_code=400, detail="Le stock ne peut pas être négatif.")
    material = db.scalar(
        select(Material).where(Material.id == material_id).with_for_update()
    )
    if material is None:
        raise HTTPException(status_code=404, detail="Matériel introuvable.")
    adjustment = stock - material.stock
    material.stock = stock
    if adjustment:
        db.add(
            StockMovement(
                material_id=material.id,
                movement_type="adjustment",
                quantity_delta=adjustment,
                effective_date=date.today(),
            )
        )
    db.commit()
    return RedirectResponse(
        "/admin/gestion?message=Stock%20corrig%C3%A9", status_code=303
    )


def create_admin(username: str, password: str) -> None:
    Base.metadata.create_all(engine)
    with SessionLocal.begin() as db:
        if db.scalar(select(Administrator).where(Administrator.username == username)):
            raise SystemExit(f"L’administrateur « {username} » existe déjà.")
        db.add(Administrator(username=username, password_hash=hash_password(password)))


def reset_admin_password(username: str, password: str) -> None:
    with SessionLocal.begin() as db:
        admin = db.scalar(select(Administrator).where(Administrator.username == username))
        if not admin:
            raise SystemExit(f"L’administrateur « {username} » est introuvable.")
        admin.password_hash = hash_password(password)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Application de rapports d'interventions")
    admin_actions = parser.add_mutually_exclusive_group()
    admin_actions.add_argument(
        "--create-admin", action="store_true", help="Créer un compte administrateur"
    )
    admin_actions.add_argument(
        "--reset-admin-password",
        action="store_true",
        help="Changer le mot de passe d’un compte administrateur",
    )
    args = parser.parse_args()
    if args.create_admin or args.reset_admin_password:
        username = input("Nom d’utilisateur administrateur : ").strip()
        if not username:
            raise SystemExit("Le nom d’utilisateur est obligatoire.")
        password = getpass.getpass("Nouveau mot de passe (12 caractères minimum) : ")
        if len(password) < 12:
            raise SystemExit("Le mot de passe doit contenir au moins 12 caractères.")
        confirmation = getpass.getpass("Confirmez le mot de passe : ")
        if password != confirmation:
            raise SystemExit("Les mots de passe ne correspondent pas.")
        if args.create_admin:
            create_admin(username, password)
            print("Compte administrateur créé.")
        else:
            reset_admin_password(username, password)
            print("Mot de passe administrateur modifié.")
    else:
        import uvicorn

        uvicorn.run(
            "app:app",
            host="0.0.0.0",
            port=int(os.getenv("PORT", "8000")),
            reload=os.getenv("RELOAD", "0") == "1",
        )
