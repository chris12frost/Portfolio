# Portfolio Zahid Mehmood

Site portfolio avec backend Python (Flask) et base SQLite.

## Contenu

```
portfolio/
  app.py              Backend Flask (API, formulaire, inbox admin)
  content.json        Tout le texte du site. Modifie ce fichier pour changer le contenu.
  static/index.html   Le site (HTML, CSS et JS dans un seul fichier)
  static/admin.html   Inbox privée pour lire les messages
  requirements.txt
  .env.example        Modèle de configuration
  data/portfolio.db   Créé au premier lancement (messages)
```

## Lancer en local

```bash
cd portfolio
python -m venv .venv
source .venv/bin/activate          # Windows : .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # Windows : copy .env.example .env
python app.py
```

Ouvre http://127.0.0.1:5000

## Inbox admin

1. Génère un token : `python -c "import secrets; print(secrets.token_urlsafe(32))"`
2. Colle-le dans `.env` : `ADMIN_TOKEN=...`
3. Redémarre, puis ouvre http://127.0.0.1:5000/admin

Tu peux lire, marquer comme lu, répondre par email et supprimer les messages.

## Alerte email (optionnel)

Remplis `SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD` et `NOTIFY_EMAIL` dans `.env`.
Avec Gmail : `smtp.gmail.com`, port `587`, et un mot de passe d'application.
Si SMTP est vide, les messages sont quand même enregistrés dans la base.

## API

| Méthode | Route | Accès | Rôle |
|---|---|---|---|
| GET | `/api/content` | public | Contenu du site (content.json) |
| POST | `/api/contact` | public | Envoi du formulaire |
| GET | `/api/messages?unread=1` | admin | Liste des messages |
| PATCH | `/api/messages/<id>` | admin | `{"is_read": true}` |
| DELETE | `/api/messages/<id>` | admin | Supprime un message |
| GET | `/api/health` | public | Test du serveur |

Accès admin : en-tête `Authorization: Bearer <ADMIN_TOKEN>`.

Protection du formulaire : validation côté serveur, champ piège anti-bot,
limite de 5 messages par IP toutes les 15 minutes, taille max 32 Ko.

## Mise en ligne

Netlify et GitHub Pages ne font tourner que des sites statiques. Ce backend
a besoin d'un hébergeur Python, par exemple Render, Railway ou PythonAnywhere.

Commande de démarrage en production :

```bash
gunicorn app:app --bind 0.0.0.0:$PORT
```

Variables à définir chez l'hébergeur : `ADMIN_TOKEN`, `TRUST_PROXY=1`,
et les variables SMTP si tu veux les alertes.

Attention : sur certains hébergeurs, le disque est effacé à chaque
redéploiement. Dans ce cas, ajoute un disque persistant et pointe
`DB_PATH` dessus, sinon tu perds les messages.

## À compléter dans content.json

- `links.email` et `links.linkedin`
- `links.cv` : mets ton CV dans `static/cv.pdf` puis écris `/static/cv.pdf`
- Les dates de début dans `experience` (actuellement "Current")
- `url` de chaque projet, si le dépôt GitHub est public
