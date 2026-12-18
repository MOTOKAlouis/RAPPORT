import os
import re
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient


database_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
database_file.close()
os.environ["DATABASE_URL"] = f"sqlite:///{database_file.name}"

import app


class InterventionFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(app.app)

    def setUp(self) -> None:
        self.client.cookies.clear()
        with app.SessionLocal.begin() as db:
            db.query(app.TechnicianCredential).delete()
            db.query(app.StockMovement).delete()
            db.query(app.StockLedgerStart).delete()
            db.query(app.Consumption).delete()
            db.query(app.PanneSignalement).delete()
            db.query(app.Intervention).delete()
            db.query(app.MonthlyReport).delete()
            db.query(app.Material).delete()
            db.query(app.Technician).delete()
            db.query(app.Administrator).delete()
            technician = app.Technician(name="Technicien test")
            assisting_technician = app.Technician(name="Technicien assistance")
            material = app.Material(label="Câble test", unit="m", stock=5)
            db.add(material)
            db.add(
                app.Administrator(
                    username="responsable",
                    password_hash=app.hash_password("mot-de-passe-test-123"),
                )
            )
            db.add(technician)
            db.add(assisting_technician)
            db.flush()
            db.add(
                app.StockLedgerStart(id=1, started_on=app.date(2026, 11, 30))
            )
            db.add(
                app.StockMovement(
                    material_id=material.id,
                    movement_type="baseline",
                    quantity_delta=5,
                    effective_date=app.date(2026, 11, 30),
                )
            )
            db.add(
                app.TechnicianCredential(
                    technician_id=technician.id,
                    username="tech.test",
                    password_hash=app.hash_password("mot-de-passe-technicien-test"),
                )
            )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()
        app.engine.dispose()
        Path(database_file.name).unlink(missing_ok=True)

    def csrf(self, response) -> str:
        return re.search(r'name="token" value="([^"]+)"', response.text).group(1)

    def login_technician(self) -> None:
        login_page = self.client.get("/techniciens/connexion", follow_redirects=False)
        if login_page.status_code == 303:
            return
        response = self.client.post(
            "/techniciens/connexion",
            data={
                "token": self.csrf(login_page),
                "username": "tech.test",
                "password": "mot-de-passe-technicien-test",
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)
        change_page = self.client.get("/techniciens/mot-de-passe")
        changed = self.client.post(
            "/techniciens/mot-de-passe",
            data={
                "token": self.csrf(change_page),
                "current_password": "mot-de-passe-technicien-test",
                "new_password": "mot-de-passe-technicien-personnel",
                "password_confirmation": "mot-de-passe-technicien-personnel",
            },
            follow_redirects=False,
        )
        self.assertEqual(changed.status_code, 303)

    def login_admin(self) -> None:
        login_page = self.client.get("/admin/login")
        response = self.client.post(
            "/admin/login",
            data={
                "token": self.csrf(login_page),
                "username": "responsable",
                "password": "mot-de-passe-test-123",
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)

    def submit_intervention(self, quantity: int, assisting_technician_id=None):
        self.login_technician()
        page = self.client.get("/interventions/nouvelle")
        return self.client.post(
            "/interventions",
            data={
                "token": self.csrf(page),
                "technician_id": "999",
                "intervention_date": "2026-12-01",
                "site": "Site de test",
                "comment": "Intervention de test",
                "assisting_technician_id": (
                    str(assisting_technician_id)
                    if assisting_technician_id is not None
                    else ""
                ),
                "material_ids": ["1"],
                "quantities": [str(quantity)],
            },
            follow_redirects=False,
        )

    def submit_signalement(self, reporter_name="Déclarant test"):
        page = self.client.get("/signalements/nouveau")
        data = {
            "token": self.csrf(page),
            "client_phone": "+33123456789",
            "site": "Client 55",
            "description": "Le camion a coupé le câble Internet.",
        }
        if reporter_name is not None:
            data["reporter_name"] = reporter_name
        return self.client.post("/signalements", data=data, follow_redirects=False)

    def test_public_can_submit_and_track_signalement_without_exposing_contact(self) -> None:
        page = self.client.get("/signalements/nouveau")
        self.assertEqual(page.status_code, 200)
        self.assertIn('name="reporter_name"', page.text)
        self.assertIn("Votre nom (facultatif)", page.text)
        name_input = next(
            line for line in page.text.splitlines() if 'name="reporter_name"' in line
        )
        self.assertNotIn("required", name_input)
        self.assertIn("Téléphone du client *", page.text)
        self.assertIn('name="client_phone"', page.text)
        self.assertNotIn('name="reporter_phone"', page.text)

        submitted = self.submit_signalement()
        self.assertEqual(submitted.status_code, 303)
        self.assertTrue(submitted.headers["location"].startswith("/signalements/suivi/"))
        tracking = self.client.get(submitted.headers["location"])
        self.assertEqual(tracking.status_code, 200)
        self.assertIn("Client 55", tracking.text)
        self.assertIn("Le camion a coupé le câble Internet.", tracking.text)
        self.assertIn("En attente de prise en charge", tracking.text)
        self.assertNotIn("Déclarant test", tracking.text)
        self.assertNotIn("+33123456789", tracking.text)

        with app.SessionLocal() as db:
            signalement = db.query(app.PanneSignalement).one()
            self.assertEqual(signalement.reporter_name, "Déclarant test")
            self.assertEqual(signalement.client_phone, "+33123456789")
            self.assertEqual(signalement.reporter_phone, "")

    def test_public_can_submit_signalement_without_a_name(self) -> None:
        submitted = self.submit_signalement(reporter_name=None)
        self.assertEqual(submitted.status_code, 303)
        with app.SessionLocal() as db:
            signalement = db.query(app.PanneSignalement).one()
            self.assertIsNone(signalement.reporter_name)

    def test_admin_can_edit_signalement_details_without_changing_its_status(self) -> None:
        submitted = self.submit_signalement()
        tracking_url = submitted.headers["location"]
        self.login_admin()

        listing = self.client.get("/admin/signalements")
        self.assertEqual(listing.status_code, 200)
        self.assertIn("Signalements", listing.text)
        self.assertIn("Client 55", listing.text)
        self.assertIn("/admin/signalements/1/modifier", listing.text)

        form = self.client.get("/admin/signalements/1/modifier")
        self.assertEqual(form.status_code, 200)
        updated = self.client.post(
            "/admin/signalements/1/modifier",
            data={
                "token": self.csrf(form),
                "reporter_name": "",
                "client_phone": "+33987654321",
                "site": "Client 55 — bâtiment B",
                "description": "Le câble a été sectionné par un camion.",
            },
            follow_redirects=False,
        )
        self.assertEqual(updated.status_code, 303)
        self.assertEqual(
            updated.headers["location"], "/admin/signalements?modifie=1"
        )

        with app.SessionLocal() as db:
            signalement = db.get(app.PanneSignalement, 1)
            self.assertIsNone(signalement.reporter_name)
            self.assertEqual(signalement.client_phone, "+33987654321")
            self.assertEqual(signalement.site, "Client 55 — bâtiment B")
            self.assertEqual(signalement.status, "pending")

        tracking = self.client.get(tracking_url)
        self.assertIn("Client 55 — bâtiment B", tracking.text)
        self.assertIn("Le câble a été sectionné par un camion.", tracking.text)
        self.assertNotIn("+33987654321", tracking.text)

    def test_signalement_admin_pages_require_admin_login(self) -> None:
        client = TestClient(app.app, follow_redirects=False)
        listing = client.get("/admin/signalements")
        edit = client.get("/admin/signalements/1/modifier")
        public_page = client.get("/signalements/nouveau")
        delete = client.post(
            "/admin/signalements/1/supprimer",
            data={"token": self.csrf(public_page)},
            follow_redirects=False,
        )
        self.assertEqual(listing.status_code, 303)
        self.assertEqual(listing.headers["location"], "/admin/login")
        self.assertEqual(edit.status_code, 303)
        self.assertEqual(edit.headers["location"], "/admin/login")
        self.assertEqual(delete.status_code, 303)
        self.assertEqual(delete.headers["location"], "/admin/login")
        client.close()

    def test_admin_can_delete_signalement_without_deleting_intervention(self) -> None:
        self.submit_signalement()
        with app.SessionLocal.begin() as db:
            intervention = app.Intervention(
                technician_id=1,
                date=app.date(2026, 12, 1),
                site="Client 55",
                comment="Intervention déjà enregistrée",
            )
            db.add(intervention)
            db.flush()
            signalement = db.get(app.PanneSignalement, 1)
            signalement.status = "resolved"
            signalement.resolved_intervention_id = intervention.id
        self.login_admin()

        listing = self.client.get("/admin/signalements")
        self.assertIn("Supprimer", listing.text)
        self.assertIn("confirm(", listing.text)
        delete_url = "/admin/signalements/1/supprimer"
        invalid_csrf = self.client.post(
            delete_url,
            data={"token": "invalid"},
            follow_redirects=False,
        )
        self.assertEqual(invalid_csrf.status_code, 403)

        deleted = self.client.post(
            delete_url,
            data={"token": self.csrf(listing)},
            follow_redirects=False,
        )
        self.assertEqual(deleted.status_code, 303)
        self.assertEqual(
            deleted.headers["location"], "/admin/signalements?supprime=1"
        )
        with app.SessionLocal() as db:
            self.assertIsNone(db.get(app.PanneSignalement, 1))
            self.assertEqual(db.query(app.Intervention).count(), 1)

    def test_technician_claims_signalement_and_closes_it_with_an_intervention(self) -> None:
        submitted = self.submit_signalement()
        tracking_url = submitted.headers["location"]

        unauthenticated = TestClient(app.app, follow_redirects=False)
        protected = unauthenticated.get("/techniciens/signalements")
        self.assertEqual(protected.status_code, 303)
        self.assertEqual(protected.headers["location"], "/techniciens/connexion")
        unauthenticated.close()

        self.login_technician()
        queue = self.client.get("/techniciens/signalements")
        self.assertEqual(queue.status_code, 200)
        self.assertIn("Déclarant test", queue.text)
        self.assertIn("Téléphone du client", queue.text)
        self.assertIn("+33123456789", queue.text)
        claim = self.client.post(
            "/techniciens/signalements/1/prendre-en-charge",
            data={"token": self.csrf(queue)},
            follow_redirects=False,
        )
        self.assertEqual(claim.status_code, 303)

        form = self.client.get("/interventions/nouvelle?signalement_id=1")
        self.assertEqual(form.status_code, 200)
        self.assertIn('name="signalement_id" value="1"', form.text)
        self.assertIn('name="site" maxlength="200" value="Client 55"', form.text)
        saved = self.client.post(
            "/interventions",
            data={
                "token": self.csrf(form),
                "intervention_date": "2026-12-01",
                "site": "Client 55",
                "comment": "Panne signalée : le câble a été coupé. Réparation effectuée.",
                "signalement_id": "1",
                "material_ids": [],
                "quantities": [],
            },
            follow_redirects=False,
        )
        self.assertEqual(saved.status_code, 303)
        with app.SessionLocal() as db:
            signalement = db.get(app.PanneSignalement, 1)
            intervention = db.get(app.Intervention, signalement.resolved_intervention_id)
            self.assertEqual(signalement.status, "resolved")
            self.assertEqual(signalement.claimed_by_technician_id, 1)
            self.assertIsNotNone(intervention)
            self.assertEqual(intervention.site, "Client 55")

        tracking = self.client.get(tracking_url)
        self.assertIn("Résolue", tracking.text)

    def test_saves_usage_and_rejects_insufficient_stock_atomically(self) -> None:
        response = self.submit_intervention(3, assisting_technician_id=2)
        self.assertEqual(response.status_code, 303)
        self.assertIn("/interventions/confirmation/", response.headers["location"])
        with app.SessionLocal() as db:
            self.assertEqual(db.get(app.Material, 1).stock, 2)
            self.assertEqual(db.query(app.Intervention).count(), 1)
            self.assertEqual(db.query(app.Consumption).one().quantity, 3)
            self.assertEqual(db.query(app.Intervention).one().technician_id, 1)
            self.assertEqual(
                db.query(app.Intervention).one().assisting_technician_id, 2
            )
            movement = (
                db.query(app.StockMovement)
                .filter_by(movement_type="consumption")
                .one()
            )
            self.assertEqual(movement.quantity_delta, -3)
        confirmation = self.client.get(response.headers["location"])
        self.assertIn("Technicien assistance", confirmation.text)
        self.assertIn("Modifier cette intervention (48 h)", confirmation.text)

        rejected = self.submit_intervention(3)
        self.assertEqual(rejected.status_code, 400)
        with app.SessionLocal() as db:
            self.assertEqual(db.get(app.Material, 1).stock, 2)
            self.assertEqual(db.query(app.Intervention).count(), 1)

    def test_admin_can_correct_the_exact_material_stock(self) -> None:
        self.login_admin()
        page = self.client.get("/admin/gestion")
        self.assertIn('name="stock"', page.text)
        corrected = self.client.post(
            "/admin/materiels/1/stock",
            data={"token": self.csrf(page), "stock": "17"},
            follow_redirects=False,
        )
        self.assertEqual(corrected.status_code, 303)
        with app.SessionLocal() as db:
            self.assertEqual(db.get(app.Material, 1).stock, 17)
            self.assertEqual(
                db.query(app.StockMovement)
                .filter_by(movement_type="adjustment")
                .one()
                .quantity_delta,
                12,
            )

        page = self.client.get("/admin/gestion")
        exhausted = self.client.post(
            "/admin/materiels/1/stock",
            data={"token": self.csrf(page), "stock": "0"},
            follow_redirects=False,
        )
        self.assertEqual(exhausted.status_code, 303)
        with app.SessionLocal() as db:
            self.assertEqual(db.get(app.Material, 1).stock, 0)
            self.assertEqual(
                db.query(app.StockMovement)
                .filter_by(movement_type="adjustment")
                .order_by(app.StockMovement.id.desc())
                .first()
                .quantity_delta,
                -17,
            )

    def test_admin_dashboard_shows_current_metrics_and_recent_signalements(self) -> None:
        self.submit_signalement()
        self.submit_signalement(reporter_name=None)
        with app.SessionLocal.begin() as db:
            db.query(app.PanneSignalement).filter_by(id=2).one().status = "in_progress"
            db.get(app.Material, 1).stock = 0
            db.add(
                app.Intervention(
                    technician_id=1,
                    date=app.date.today(),
                    site="Intervention du tableau de bord",
                    comment="Travaux de test",
                )
            )
        self.login_admin()

        dashboard = self.client.get("/admin")
        self.assertEqual(dashboard.status_code, 200)
        self.assertNotIn(
            'href="/signalements/nouveau">Signaler une panne</a>', dashboard.text
        )
        self.assertRegex(
            dashboard.text,
            r"Signalements en attente</span>\s*<strong>1</strong>",
        )
        self.assertRegex(
            dashboard.text,
            r"Signalements en cours</span>\s*<strong>1</strong>",
        )
        self.assertRegex(
            dashboard.text,
            r"Interventions ce mois</span>\s*<strong>1</strong>",
        )
        self.assertRegex(
            dashboard.text,
            r"Matériels épuisés</span>\s*<strong>1</strong>",
        )
        self.assertIn("Derniers signalements", dashboard.text)
        self.assertIn("Intervention du tableau de bord", dashboard.text)

    def test_technician_profile_shows_own_name_username_and_password_option(self) -> None:
        unauthenticated = TestClient(app.app, follow_redirects=False)
        denied = unauthenticated.get("/techniciens/profil")
        self.assertEqual(denied.status_code, 303)
        self.assertEqual(denied.headers["location"], "/techniciens/connexion")
        unauthenticated.close()

        self.login_technician()
        profile = self.client.get("/techniciens/profil")
        self.assertEqual(profile.status_code, 200)
        self.assertIn("Technicien test", profile.text)
        self.assertIn("tech.test", profile.text)
        self.assertIn('href="/techniciens/mot-de-passe"', profile.text)
        self.assertIn('href="/techniciens/profil"', profile.text)

    def test_report_shows_reference_stock_when_month_starts_before_tracking(self) -> None:
        self.login_admin()
        report = self.client.get("/admin/rapport?mois=11&annee=2026")
        self.assertEqual(report.status_code, 200)
        self.assertIn("stock d’ouverture du mois ne peut pas être reconstitué", report.text)
        self.assertIn("30/11/2026", report.text)
        self.assertIn("Stock de référence au 30/11/2026", report.text)
        self.assertIn(
            "<td>Câble test</td>\n"
            "        <td>m</td>\n"
            "        <td>5</td>\n"
            "        <td>0</td>\n"
            "        <td>0</td>\n"
            "        <td>5</td>",
            report.text,
        )

    def test_report_shows_logged_material_entries_when_opening_stock_is_unknown(self) -> None:
        with app.SessionLocal.begin() as db:
            material = app.Material(label="Matériel ajouté", unit="pièce", stock=7)
            db.add(material)
            db.flush()
            db.add(
                app.StockMovement(
                    material_id=material.id,
                    movement_type="adjustment",
                    quantity_delta=7,
                    effective_date=app.date(2026, 11, 30),
                )
            )
        self.login_admin()

        report = self.client.get("/admin/rapport?mois=11&annee=2026")
        self.assertIn("stock d’ouverture du mois ne peut pas être reconstitué", report.text)
        self.assertIn(
            "<td>Matériel ajouté</td>\n"
            "        <td>pièce</td>\n"
            "        <td>0</td>\n"
            "        <td>7</td>\n"
            "        <td>0</td>\n"
            "        <td>7</td>",
            report.text,
        )

    def test_report_shows_tracking_start_stock_as_labeled_reference(self) -> None:
        with app.SessionLocal.begin() as db:
            tracking = db.get(app.StockLedgerStart, 1)
            tracking.started_on = app.date(2026, 12, 10)
            baseline = db.query(app.StockMovement).filter_by(
                movement_type="baseline"
            ).one()
            baseline.effective_date = app.date(2026, 12, 10)
            material = app.Material(
                label="Matériel ajouté en cours de période", unit="pièce", stock=7
            )
            intervention = app.Intervention(
                technician_id=1,
                date=app.date(2026, 12, 15),
                site="Site avec sortie",
                comment="Consommation après la référence",
            )
            db.add_all([material, intervention])
            db.flush()
            db.add(
                app.StockMovement(
                    material_id=material.id,
                    movement_type="adjustment",
                    quantity_delta=7,
                    effective_date=app.date(2026, 12, 12),
                )
            )
            db.add(
                app.StockMovement(
                    material_id=1,
                    movement_type="adjustment",
                    quantity_delta=4,
                    effective_date=app.date(2026, 12, 12),
                )
            )
            db.add_all(
                [
                    app.Consumption(
                        intervention_id=intervention.id,
                        material_id=1,
                        quantity=2,
                    ),
                    app.StockMovement(
                        material_id=1,
                        movement_type="consumption",
                        quantity_delta=-2,
                        effective_date=app.date(2026, 12, 15),
                        intervention_id=intervention.id,
                    ),
                ]
            )
        self.login_admin()

        report = self.client.get("/admin/rapport?mois=12&annee=2026")
        self.assertIn("Stock de référence au 10/12/2026", report.text)
        self.assertIn(
            "et non au premier jour du mois",
            report.text,
        )
        self.assertIn(
            "<td>Câble test</td>\n"
            "        <td>m</td>\n"
            "        <td>5</td>\n"
            "        <td>4</td>\n"
            "        <td>2</td>\n"
            "        <td>7</td>",
            report.text,
        )
        self.assertIn(
            "<td>Matériel ajouté en cours de période</td>\n"
            "        <td>pièce</td>\n"
            "        <td>0</td>\n"
            "        <td>7</td>\n"
            "        <td>0</td>\n"
            "        <td>7</td>",
            report.text,
        )

    def test_report_counts_baseline_as_opening_stock_on_tracking_start(self) -> None:
        with app.SessionLocal.begin() as db:
            tracking = db.get(app.StockLedgerStart, 1)
            tracking.started_on = app.date(2026, 12, 1)
            baseline = db.query(app.StockMovement).filter_by(
                movement_type="baseline"
            ).one()
            baseline.effective_date = app.date(2026, 12, 1)
            intervention = app.Intervention(
                technician_id=1,
                date=app.date(2026, 12, 1),
                site="Site avec consommation",
                comment="Consommation du jour initial",
            )
            material = app.Material(
                label="Matériel ajouté en cours de mois", unit="pièce", stock=7
            )
            db.add_all([intervention, material])
            db.flush()
            db.add_all(
                [
                    app.Consumption(
                        intervention_id=intervention.id,
                        material_id=1,
                        quantity=2,
                    ),
                    app.StockMovement(
                        material_id=1,
                        movement_type="consumption",
                        quantity_delta=-2,
                        effective_date=app.date(2026, 12, 1),
                        intervention_id=intervention.id,
                    ),
                    app.StockMovement(
                        material_id=material.id,
                        movement_type="adjustment",
                        quantity_delta=7,
                        effective_date=app.date(2026, 12, 5),
                    ),
                ]
            )
        self.login_admin()

        report = self.client.get("/admin/rapport?mois=12&annee=2026")
        self.assertNotIn("ne peuvent pas être reconstitués", report.text)
        self.assertIn(
            "<td>Câble test</td>\n"
            "        <td>m</td>\n"
            "        <td>5</td>\n"
            "        <td>0</td>\n"
            "        <td>2</td>\n"
            "        <td>3</td>",
            report.text,
        )
        self.assertIn(
            "<td>Matériel ajouté en cours de mois</td>\n"
            "        <td>pièce</td>\n"
            "        <td>0</td>\n"
            "        <td>7</td>\n"
            "        <td>0</td>\n"
            "        <td>7</td>",
            report.text,
        )

    def test_technician_is_warned_when_material_stock_is_empty(self) -> None:
        with app.SessionLocal.begin() as db:
            db.get(app.Material, 1).stock = 0
        self.login_technician()
        page = self.client.get("/interventions/nouvelle")
        self.assertIn("ÉPUISÉ — contactez le responsable", page.text)

        response = self.client.post(
            "/interventions",
            data={
                "token": self.csrf(page),
                "intervention_date": "2026-12-01",
                "site": "Site de test",
                "comment": "Intervention de test",
                "material_ids": ["1"],
                "quantities": ["1"],
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Câble test", response.json()["detail"])
        self.assertIn("0 m disponible", response.json()["detail"])
        with app.SessionLocal() as db:
            self.assertEqual(db.get(app.Material, 1).stock, 0)
            self.assertEqual(db.query(app.Intervention).count(), 0)

    def test_technician_sees_remaining_stock_without_a_stock_edit_field(self) -> None:
        self.login_technician()
        page = self.client.get("/interventions/nouvelle")
        self.assertIn("Stock restant : 5 m", page.text)
        self.assertNotRegex(page.text, r'<input[^>]+name="stock"')

        response = self.client.post(
            "/interventions",
            data={
                "token": self.csrf(page),
                "intervention_date": "2026-12-01",
                "site": "Site de test",
                "comment": "Intervention de test",
                "material_ids": ["1"],
                "quantities": ["2"],
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)
        updated_page = self.client.get("/interventions/nouvelle")
        self.assertIn("Stock restant : 3 m", updated_page.text)
        self.assertNotRegex(updated_page.text, r'<input[^>]+name="stock"')

    def test_technician_can_view_team_monthly_report_without_print_controls(self) -> None:
        self.submit_intervention(1, assisting_technician_id=2)
        report = self.client.get("/techniciens/rapport?mois=12&annee=2026")
        self.assertEqual(report.status_code, 200)
        self.assertIn("Site de test", report.text)
        self.assertIn("Technicien assistance", report.text)
        self.assertIn("Mes interventions", report.text)
        self.assertIn("Mon mot de passe", report.text)
        self.assertIn(
            "Technicien assistance</td><td>1</td>",
            report.text,
        )
        self.assertIn('action="/techniciens/rapport"', report.text)
        self.assertIn('class="container print-disabled"', report.text)
        self.assertNotIn("Imprimer / PDF", report.text)
        self.assertNotIn("/admin/rapport/commentaire", report.text)

        unauthenticated = TestClient(app.app, follow_redirects=False)
        response = unauthenticated.get("/techniciens/rapport")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/techniciens/connexion")
        unauthenticated.close()

    def test_technician_can_edit_own_intervention_within_48_hours_and_reconcile_stock(
        self,
    ) -> None:
        created = self.submit_intervention(1)
        intervention_id = int(created.headers["location"].rsplit("/", 1)[1])
        listing = self.client.get("/techniciens/interventions")
        self.assertIn("Modifier", listing.text)
        page = self.client.get(
            f"/techniciens/interventions/{intervention_id}/modifier"
        )
        self.assertEqual(page.status_code, 200)
        self.assertIn('name="assisting_technician_id"', page.text)
        updated = self.client.post(
            f"/techniciens/interventions/{intervention_id}/modifier",
            data={
                "token": self.csrf(page),
                "intervention_date": "2026-12-02",
                "site": "Site modifié",
                "comment": "Commentaire modifié",
                "assisting_technician_id": "2",
                "material_ids": ["1"],
                "quantities": ["2"],
            },
            follow_redirects=False,
        )
        self.assertEqual(updated.status_code, 303)
        with app.SessionLocal() as db:
            intervention = db.get(app.Intervention, intervention_id)
            self.assertEqual(intervention.site, "Site modifié")
            self.assertEqual(intervention.comment, "Commentaire modifié")
            self.assertEqual(intervention.assisting_technician_id, 2)
            self.assertEqual(intervention.consumptions[0].quantity, 2)
            self.assertEqual(db.get(app.Material, 1).stock, 3)
            correction = (
                db.query(app.StockMovement)
                .filter_by(intervention_id=intervention_id, movement_type="adjustment")
                .one()
            )
            self.assertEqual(correction.quantity_delta, -1)

        page = self.client.get(
            f"/techniciens/interventions/{intervention_id}/modifier"
        )
        rejected = self.client.post(
            f"/techniciens/interventions/{intervention_id}/modifier",
            data={
                "token": self.csrf(page),
                "intervention_date": "2026-12-02",
                "site": "Site rejeté",
                "comment": "Stock insuffisant",
                "assisting_technician_id": "2",
                "material_ids": ["1"],
                "quantities": ["6"],
            },
            follow_redirects=False,
        )
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("5 m disponible", rejected.json()["detail"])
        with app.SessionLocal() as db:
            intervention = db.get(app.Intervention, intervention_id)
            self.assertEqual(intervention.site, "Site modifié")
            self.assertEqual(intervention.consumptions[0].quantity, 2)
            self.assertEqual(db.get(app.Material, 1).stock, 3)

    def test_technician_cannot_select_themselves_as_assistant(self) -> None:
        response = self.submit_intervention(1, assisting_technician_id=1)
        self.assertEqual(response.status_code, 400)
        self.assertIn("autre personne", response.json()["detail"])
        with app.SessionLocal() as db:
            self.assertEqual(db.query(app.Intervention).count(), 0)

    def test_technician_cannot_edit_other_technician_intervention_or_expired_one(
        self,
    ) -> None:
        created = self.submit_intervention(1)
        intervention_id = int(created.headers["location"].rsplit("/", 1)[1])
        with app.SessionLocal.begin() as db:
            db.add(
                app.TechnicianCredential(
                    technician_id=2,
                    username="assistant.test",
                    password_hash=app.hash_password("mot-de-passe-assistant-test"),
                    must_change_password=False,
                )
            )
        other_client = TestClient(app.app, follow_redirects=False)
        login_page = other_client.get("/techniciens/connexion")
        login = other_client.post(
            "/techniciens/connexion",
            data={
                "token": self.csrf(login_page),
                "username": "assistant.test",
                "password": "mot-de-passe-assistant-test",
            },
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 303)
        forbidden = other_client.get(
            f"/techniciens/interventions/{intervention_id}/modifier"
        )
        self.assertEqual(forbidden.status_code, 404)
        other_client.close()

        with app.SessionLocal.begin() as db:
            intervention = db.get(app.Intervention, intervention_id)
            intervention.created_at = app.datetime.now() - app.timedelta(hours=49)
        expired = self.client.get(
            f"/techniciens/interventions/{intervention_id}/modifier"
        )
        self.assertEqual(expired.status_code, 403)
        self.assertIn("48 heures est expiré", expired.json()["detail"])
        listing = self.client.get("/techniciens/interventions")
        self.assertIn("Délai expiré", listing.text)
        self.assertNotIn(
            f"/techniciens/interventions/{intervention_id}/modifier", listing.text
        )

    def test_monthly_report_requires_login_and_includes_saved_activity(self) -> None:
        self.submit_intervention(1)
        self.submit_signalement()
        self.submit_signalement()
        self.submit_signalement()
        with app.SessionLocal.begin() as db:
            waiting = db.get(app.PanneSignalement, 1)
            waiting.description = "Panne toujours en attente"
            in_progress = db.get(app.PanneSignalement, 2)
            in_progress.status = "in_progress"
            in_progress.description = "Panne en cours de résolution"
            resolved = db.get(app.PanneSignalement, 3)
            resolved.status = "resolved"
            resolved.description = "Panne déjà résolue"
        unauthenticated = TestClient(app.app, follow_redirects=False)
        self.assertEqual(unauthenticated.get("/admin/rapport").status_code, 303)
        login_page = self.client.get("/admin/login")
        login = self.client.post(
            "/admin/login",
            data={
                "token": self.csrf(login_page),
                "username": "responsable",
                "password": "mot-de-passe-test-123",
            },
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 303)
        report = self.client.get("/admin/rapport?mois=12&annee=2026")
        self.assertEqual(report.status_code, 200)
        self.assertIn("Site de test", report.text)
        self.assertIn("Câble test", report.text)
        self.assertIn("Stock initial", report.text)
        self.assertIn("Stock restant", report.text)
        self.assertIn("Client / site", report.text)
        self.assertIn("Commentaire terrain", report.text)
        self.assertIn("Matériel utilisé", report.text)
        self.assertIn("class=\"interventions-table\"", report.text)
        self.assertIn("Intervention de test", report.text)
        self.assertIn("Signalements non résolus", report.text)
        self.assertIn("Panne toujours en attente", report.text)
        self.assertIn("En attente", report.text)
        self.assertIn("Panne en cours de résolution", report.text)
        self.assertNotIn("Panne déjà résolue", report.text)
        self.assertIn(
            "Câble test</td>\n        <td>m</td>\n        <td>5</td>\n        <td>0</td>\n        <td>1</td>\n        <td>4</td>",
            report.text,
        )

    def test_deployment_health_endpoint(self) -> None:
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_primary_navigation_promotes_intervention_entry(self) -> None:
        response = self.client.get("/interventions/nouvelle", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/techniciens/connexion")
        response = self.client.get("/techniciens/connexion")
        self.assertEqual(response.status_code, 200)
        self.assertIn('id="sidebar"', response.text)
        self.assertIn('class="sidebar-toggle"', response.text)
        self.assertIn("Connexion technicien", response.text)
        self.assertIn(
            '<a class="primary-action" href="/signalements/nouveau">Signaler une panne</a>',
            response.text,
        )

    def test_technician_login_is_required_and_password_change_is_forced(self) -> None:
        unauthenticated = TestClient(app.app, follow_redirects=False)
        response = unauthenticated.get("/interventions/nouvelle")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/techniciens/connexion")

        login_page = self.client.get("/techniciens/connexion")
        login = self.client.post(
            "/techniciens/connexion",
            data={
                "token": self.csrf(login_page),
                "username": "tech.test",
                "password": "mot-de-passe-technicien-test",
            },
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 303)
        forced_change = self.client.get(
            "/interventions/nouvelle", follow_redirects=False
        )
        self.assertEqual(forced_change.status_code, 303)
        self.assertEqual(
            forced_change.headers["location"], "/techniciens/mot-de-passe"
        )
        change_page = self.client.get("/techniciens/mot-de-passe")
        self.assertIn("mot de passe provisoire", change_page.text)
        changed = self.client.post(
            "/techniciens/mot-de-passe",
            data={
                "token": self.csrf(change_page),
                "current_password": "mot-de-passe-technicien-test",
                "new_password": "mot-de-passe-technicien-personnel",
                "password_confirmation": "mot-de-passe-technicien-personnel",
            },
            follow_redirects=False,
        )
        self.assertEqual(changed.status_code, 303)
        form = self.client.get("/interventions/nouvelle")
        self.assertEqual(form.status_code, 200)
        self.assertIn("Les champs marqués * sont obligatoires.", form.text)
        self.assertNotIn("SAISIE TERRAIN", form.text)
        self.assertNotIn("Connecté comme", form.text)
        self.assertNotIn('name="technician_id"', form.text)
        with app.SessionLocal() as db:
            credential = db.get(app.TechnicianCredential, 1)
            self.assertFalse(credential.must_change_password)
            self.assertFalse(
                app.verify_password("mot-de-passe-technicien-test", credential.password_hash)
            )
            self.assertTrue(
                app.verify_password(
                    "mot-de-passe-technicien-personnel", credential.password_hash
                )
            )

    def test_disabled_technician_cannot_log_in(self) -> None:
        self.login_technician()
        with app.SessionLocal.begin() as db:
            db.get(app.Technician, 1).active = False
        protected = self.client.get("/interventions/nouvelle", follow_redirects=False)
        self.assertEqual(protected.status_code, 303)

        login_page = self.client.get("/techniciens/connexion")
        response = self.client.post(
            "/techniciens/connexion",
            data={
                "token": self.csrf(login_page),
                "username": "tech.test",
                "password": "mot-de-passe-technicien-test",
            },
            follow_redirects=False,
        )
        self.assertEqual(
            response.headers["location"],
            "/techniciens/connexion?erreur=Identifiant%20ou%20mot%20de%20passe%20incorrect",
        )

    def test_technician_login_uses_same_generic_error_for_unknown_username_and_bad_password(
        self,
    ) -> None:
        page = self.client.get("/techniciens/connexion")
        token = self.csrf(page)
        errors = []
        for username, password in (
            ("inconnu", "mot-de-passe-invalide"),
            ("tech.test", "mot-de-passe-invalide"),
        ):
            response = self.client.post(
                "/techniciens/connexion",
                data={"token": token, "username": username, "password": password},
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 303)
            error_page = self.client.get(response.headers["location"])
            errors.append(error_page.text)
        self.assertEqual(errors[0], errors[1])
        self.assertIn("Identifiant ou mot de passe incorrect", errors[0])

    def test_admin_can_create_or_reset_a_technician_account(self) -> None:
        self.login_admin()
        with app.SessionLocal.begin() as db:
            db.delete(db.get(app.TechnicianCredential, 1))
        page = self.client.get("/admin/gestion")
        response = self.client.post(
            "/admin/techniciens/1/compte",
            data={
                "token": self.csrf(page),
                "username": "tech.created",
                "password": "mot-de-passe-cree",
                "password_confirmation": "mot-de-passe-cree",
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)
        with app.SessionLocal() as db:
            credential = db.get(app.TechnicianCredential, 1)
            self.assertEqual(credential.username, "tech.created")
            self.assertTrue(credential.must_change_password)
            self.assertTrue(
                app.verify_password("mot-de-passe-cree", credential.password_hash)
            )

        technician_client = TestClient(app.app, follow_redirects=False)
        login_page = technician_client.get("/techniciens/connexion")
        login = technician_client.post(
            "/techniciens/connexion",
            data={
                "token": self.csrf(login_page),
                "username": "tech.created",
                "password": "mot-de-passe-cree",
            },
        )
        self.assertEqual(login.status_code, 303)
        first_form = technician_client.get(
            "/interventions/nouvelle", follow_redirects=False
        )
        self.assertEqual(first_form.status_code, 303)
        self.assertEqual(first_form.headers["location"], "/techniciens/mot-de-passe")

        page = self.client.get("/admin/gestion")
        response = self.client.post(
            "/admin/techniciens/1/compte",
            data={
                "token": self.csrf(page),
                "username": "tech.updated",
                "password": "mot-de-passe-mis-a-jour",
                "password_confirmation": "mot-de-passe-mis-a-jour",
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)
        with app.SessionLocal() as db:
            credential = db.get(app.TechnicianCredential, 1)
            self.assertEqual(credential.username, "tech.updated")
            self.assertTrue(credential.must_change_password)
            self.assertTrue(
                app.verify_password("mot-de-passe-mis-a-jour", credential.password_hash)
            )
            self.assertFalse(
                app.verify_password("mot-de-passe-cree", credential.password_hash)
            )
        stale_session = technician_client.get(
            "/interventions/nouvelle", follow_redirects=False
        )
        self.assertEqual(stale_session.status_code, 303)
        technician_client.close()

    def test_intervention_submission_requires_a_technician_session(self) -> None:
        anonymous = TestClient(app.app, follow_redirects=False)
        login_page = anonymous.get("/techniciens/connexion")
        response = anonymous.post(
            "/interventions",
            data={
                "token": self.csrf(login_page),
                "technician_id": "1",
                "intervention_date": "2026-12-01",
                "site": "Site de test",
                "comment": "Intervention non authentifiée",
                "material_ids": ["1"],
                "quantities": ["1"],
            },
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/techniciens/connexion")
        anonymous.close()

    def test_reset_admin_password_replaces_the_existing_password(self) -> None:
        app.reset_admin_password("responsable", "nouveau-mot-de-passe-test")
        with app.SessionLocal() as db:
            admin = db.query(app.Administrator).filter_by(username="responsable").one()
            self.assertTrue(
                app.verify_password("nouveau-mot-de-passe-test", admin.password_hash)
            )
            self.assertFalse(
                app.verify_password("mot-de-passe-test-123", admin.password_hash)
            )


if __name__ == "__main__":
    unittest.main()
