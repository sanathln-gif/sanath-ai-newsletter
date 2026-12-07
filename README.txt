SIGNALBRIEF — LOCAL NEWS WEBSITE + WEEKLY NEWSLETTER

START THE WEBSITE
1. Extract this ZIP into a normal folder.
2. Double-click START_SIGNALBRIEF.bat.
3. Wait until setup finishes, then open http://127.0.0.1:5000 in Chrome.
4. Keep the black Command Prompt window open while using the site.

NEWSLETTER FORM
The bottom of the homepage now has a weekly newsletter sign-up. Subscribers choose a topic and their email address. Subscriber records are stored in signalbrief_subscribers.db (SQLite). Duplicate email addresses update their existing topic rather than creating duplicate records. Each email includes an unsubscribe link.

IMPORTANT: CONFIGURE EMAIL BEFORE REAL EMAILS CAN BE SENT
The form can save subscribers without SMTP configured, but weekly emails will not be delivered until you configure an email sender.
1. Open the SignalBrief folder.
2. Make a copy of .env.example and name the copy .env (exactly .env, not .env.txt).
3. Open .env in Notepad.
4. Add your SMTP provider details. For Gmail, use smtp.gmail.com, port 587, your Gmail address, and a Google App Password (not your normal Gmail password). App Passwords require 2-Step Verification on the Google account.
5. Save .env and restart START_SIGNALBRIEF.bat. Never share your .env file or publish it to GitHub.

SCHEDULE AND LOCAL COMPUTER LIMITATION
The newsletter is scheduled for every Monday at 08:00 Europe/Berlin time. This schedule runs inside the local Python server. Your computer must be on, connected to the internet, and SignalBrief must be running at that time. A local address (127.0.0.1) is only accessible on your computer. For reliable delivery even when your computer is off, deploy the app to an always-on hosting service and set PUBLIC_BASE_URL to its public HTTPS address.

TESTING
1. Configure SMTP first.
2. Start SignalBrief and subscribe using an email address you can access.
3. To test delivery immediately, open a separate Command Prompt in the SignalBrief folder, activate the virtual environment with .venv\Scripts\activate, then run: python -c "from app import init_db, send_weekly_digests; init_db(); send_weekly_digests()"
4. Check your inbox and spam folder. This sends a test digest to every active subscriber, so only use it when appropriate.

TROUBLESHOOTING
- Python not found: install Python 3.10+ and enable Add Python to PATH.
- Packages fail to install: check internet connection and rerun the batch file.
- Email authentication fails: check SMTP settings and use an app password where required.
- No email is sent at the scheduled time: the local server/computer must be running, and SMTP must be configured.
- Local unsubscribe links only work on the same computer. Set PUBLIC_BASE_URL after public deployment.

NEWS DATA
The site continues to use Google News RSS searches to surface articles from the listed publishers. Availability and ranking depend on Google News and publishers.
