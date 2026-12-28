# Hajri

Hajri means attendance in Hindi and Gujarati. It is a small HR app in Django for more than one company. Each company has its own people, its own employee form and its own records, and can't see anyone else's.

- **Custom fields:** an admin adds fields to their company's employee form, with no code change
- **Monthly register:** who was present, on leave or not in, for the whole month
- **Attendance:** check in and check out, once a day, also over midnight. HR can correct a time or remove a wrong check-in. Monthly download for Excel
- **Leave:** ask for paid or unpaid leave, and HR approves or rejects it. A request can be withdrawn until then. Each company sets its paid leave days a year
- **Payslips:** created for a finished month, with a PDF that also prints names in Gujarati, Hindi and seven more Indian scripts. Pay stops on the last working day
- **Roles:** admin, HR and employee. Only an admin sets the pay and creates the payslips of HR and admins. HR and admin rights end after the last working day
- **REST API** with the same rules as the pages

All companies and people in the demo are invented. This is a sample project: tax, PF and other payroll rules are left out.

## Run it

Needs Python 3.12.

```
python -m venv .venv
.venv\Scripts\activate          (Mac or Linux: source .venv/bin/activate)
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo
python manage.py runserver
```

Open http://127.0.0.1:8000 and pick a demo login. `python manage.py seed_demo --reset` starts the demo again.

Run the tests with `python manage.py test`.

## Where things are

| File | What it does |
| --- | --- |
| `hr/access.py` | Who can see which records. Pages and API both use it |
| `hr/services.py` | Check in, leave and payslip rules |
| `hr/register.py` | The monthly register on the Today page |
| `hr/leave_balance.py` | Paid leave left in a year |
| `hr/pay.py` | The pay rule: salary x paid days / days in the month |
| `hr/pdf.py` | The payslip PDF. Its Noto fonts are in `hr/pdf_fonts/` |
| `hr/login_limit.py` | 10 wrong passwords from one address, then a wait of 15 minutes |
| `hr/extra_fields.py` | Checks custom field values |
| `hr/api.py` | REST API |
| `hr/tests/` | Tests |

## API

Get a token from `POST /api/token/` with `username` and `password`. Send it as `Authorization: Token <token>`. A new password ends the old token.

| Address | What you can do |
| --- | --- |
| `/api/employees/` | List and read. HR can also add and change |
| `/api/custom-fields/` | List your company's fields (HR) |
| `/api/attendance/` | List. `POST check-in/` and `check-out/` |
| `/api/leave/` | List and ask. `balance/` gives your paid days left. `POST <id>/withdraw/` takes back your own request. HR: `POST <id>/approve/` or `<id>/reject/` |
| `/api/payslips/` | List and read. `<id>/pdf/` gives the PDF |

## Put it online

`render.yaml` sets up the web service on Render. It asks for `DATABASE_URL`, which can be a free PostgreSQL database. On another host:

Set `SECRET_KEY` (long and random), `ALLOWED_HOSTS` and `DATABASE_URL`. If more than one proxy stands in front of the app, set `NUM_PROXIES`. Run `python manage.py migrate` and `python manage.py collectstatic`, then start `gunicorn config.wsgi`.

`DEMO=1` shows the demo logins, which have a public password. Never use it with real data.
