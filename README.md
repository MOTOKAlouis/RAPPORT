# Rapport d’interventions

Application web responsive pour la saisie terrain, le suivi des stocks et les rapports mensuels imprimables. La base SQLite est créée automatiquement dans `rapport.db`.

## Démarrer en local (Windows)

Dans PowerShell, commencez par vous placer dans le dossier du projet. Les commandes ci-dessous utilisent directement Python de l’environnement virtuel, sans activer de script PowerShell :

```powershell
Set-Location "C:\Users\DELL\Documents\PRJ\RAPPORT"
py -m venv .venv
& ".\.venv\Scripts\python.exe" -m pip install -r requirements.txt
& ".\.venv\Scripts\python.exe" app.py --create-admin
& ".\.venv\Scripts\python.exe" app.py
```

La commande de création du compte vous demandera un nom d’utilisateur et un mot de passe. Une fois le serveur démarré, ouvrez `http://127.0.0.1:8000`. Les techniciens se connectent sur `/techniciens/connexion`; la gestion et les rapports nécessitent une connexion administrateur.

## Premiers réglages

1. Connectez-vous sur `/admin/login`.
2. Dans **Gestion**, ajoutez les techniciens, le catalogue matériel et le stock initial.
3. Pour chaque technicien, créez un identifiant et un mot de passe provisoire d’au moins 12 caractères. Communiquez-les individuellement par un canal privé; le mot de passe est stocké sous forme hachée. Le technicien devra le changer dès sa première connexion; le responsable peut réinitialiser l’accès.
4. Partagez le lien `/techniciens/connexion` aux techniciens. Après connexion, le formulaire associe automatiquement l’intervention au compte utilisé; ils peuvent aussi préciser un technicien assistant.
5. Les techniciens peuvent consulter le rapport mensuel de l’équipe depuis **Rapport mensuel** sans pouvoir l’imprimer. **Mes interventions** permet à chacun de modifier ses propres fiches pendant les 48 heures suivant leur enregistrement.
6. Consultez `/admin/rapport` pour saisir le commentaire mensuel et imprimer ou enregistrer le rapport en PDF. Le rapport détaille le stock initial, les ajustements, les sorties et le stock final; l’historique de stock commence au déploiement de cette fonctionnalité. Les périodes antérieures ne peuvent pas être reconstituées précisément.

Le compte administrateur se crée en ligne de commande. Les techniciens doivent se connecter pour saisir une intervention; la gestion, les commentaires du rapport et l’impression restent réservés à l’administration.

## Configuration et mise en ligne

- `DATABASE_URL` : URL SQLAlchemy de la base (SQLite par défaut; PostgreSQL possible avec son pilote installé).
- `SESSION_SECRET` : clé aléatoire persistante pour signer les sessions.
- `COOKIE_HTTPS_ONLY=1` : activer les cookies sécurisés derrière HTTPS.

### Proposition gratuite : Render + Neon

Cette configuration utilise Render pour le site et Neon pour PostgreSQL. Le fichier `render.yaml` décrit le service web; Render demandera la variable `DATABASE_URL` lors de la création du service. Dans Neon, créez un projet PostgreSQL, copiez sa chaîne de connexion et collez-la comme variable secrète dans Render. Le pilote PostgreSQL est inclus dans `requirements.txt`; les URL `postgresql://` de Neon sont prises en charge.

Pour le développement local, le CLI Neon peut placer les identifiants dans `.env.local`; l’application charge automatiquement ce fichier. Il est ignoré par Git et ne doit jamais être envoyé au dépôt.

1. Créez vos comptes Render, Neon et GitHub.
2. Créez un dépôt GitHub privé vide. Dans PowerShell, à la racine du projet, envoyez les fichiers (le fichier `.gitignore` exclut l’environnement virtuel, la base locale et les secrets) :

   ```powershell
   git init
   git add .
   git commit -m "Préparer le déploiement"
   git branch -M main
   git remote add origin https://github.com/MOTOKAlouis/RAPPORT.git
   git push -u origin main
   ```

   Remplacez l’adresse par celle de votre dépôt privé. Ne mettez jamais de chaîne de connexion ou de mot de passe dans le dépôt.
3. Créez une base de données dans Neon et copiez sa chaîne de connexion.
4. Dans Render, choisissez **New > Blueprint**, connectez le dépôt GitHub, puis fournissez la variable `DATABASE_URL` demandée. La clé `SESSION_SECRET` sera générée automatiquement.
5. Attendez la fin du déploiement. Render affichera une URL publique en `onrender.com`.
6. Créez le compte administrateur avec l’option Shell du service si elle est disponible. Sinon, depuis PowerShell à la racine du projet, configurez temporairement la chaîne Neon puis lancez la commande de création du compte :

   ```powershell
   $env:DATABASE_URL = "COLLEZ_ICI_LA_CHAINE_DE_CONNEXION_NEON"
   & ".\.venv\Scripts\python.exe" app.py --create-admin
   Remove-Item Env:DATABASE_URL
   ```

   La commande vous demandera un nom et un mot de passe. Ne partagez pas la chaîne Neon et retirez-la de l’environnement après usage.

**Limites du gratuit :** Render met le site en veille après 15 minutes sans visite; le premier chargement suivant peut prendre environ une minute. Neon Free suspend aussi sa base après une période d’inactivité et applique des quotas d’usage et de stockage. Ces offres conviennent à un essai, mais ne garantissent pas la disponibilité continue ni la sauvegarde à long terme. Vérifiez les limites actuelles de [Render](https://render.com/docs/free) et [Neon](https://neon.com/pricing) avant d’y stocker des données opérationnelles importantes. Gardez les variables secrètes dans les réglages de l’hébergeur et vérifiez le service Render actif avant toute modification.
