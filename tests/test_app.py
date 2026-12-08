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
        with app.SessionLocal.begin() as db:
            db.query(app.Consumption).delete()
            db.query(app.Intervention).delete()
            db.query(app.MonthlyReport).delete()
            db.query(app.Material).delete()
            db.query(app.Technician).delete()
            db.query(app.Administrator).delete()
            db.add(app.Technician(name="Technicien test"))
            db.add(app.Material(label="Câble test", unit="m", stock=5))
            db.add(
                app.Administrator(
                    username="responsable",
                    password_hash=app.hash_password("mot-de-passe-test-123"),
                )
            )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()
        app.engine.dispose()
        Path(database_file.name).unlink(missing_ok=True)

    def csrf(self, response) -> str:
        return re.search(r'name="token" value="([^"]+)"', response.text).group(1)

    def submit_intervention(self, quantity: int):
        page = self.client.get("/interventions/nouvelle")
        return self.client.post(
            "/interventions",
            data={
                "token": self.csrf(page),
                "technician_id": "1",
                "intervention_date": "2026-12-01",
                "site": "Site de test",
                "comment": "Intervention de test",
                "material_ids": ["1"],
                "quantities": [str(quantity)],
            },
            follow_redirects=False,
        )

    def test_saves_usage_and_rejects_insufficient_stock_atomically(self) -> None:
        response = self.submit_intervention(3)
        self.assertEqual(response.status_code, 303)
        self.assertIn("/interventions/confirmation/", response.headers["location"])
        with app.SessionLocal() as db:
            self.assertEqual(db.get(app.Material, 1).stock, 2)
            self.assertEqual(db.query(app.Intervention).count(), 1)
            self.assertEqual(db.query(app.Consumption).one().quantity, 3)

        rejected = self.submit_intervention(3)
        self.assertEqual(rejected.status_code, 400)
        with app.SessionLocal() as db:
            self.assertEqual(db.get(app.Material, 1).stock, 2)
            self.assertEqual(db.query(app.Intervention).count(), 1)

    def test_monthly_report_requires_login_and_includes_saved_activity(self) -> None:
        self.submit_intervention(1)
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

    def test_deployment_health_endpoint(self) -> None:
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_primary_navigation_promotes_intervention_entry(self) -> None:
        response = self.client.get("/interventions/nouvelle")
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            '<a class="primary-action" href="/interventions/nouvelle">Panne résolue</a>',
            response.text,
        )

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
