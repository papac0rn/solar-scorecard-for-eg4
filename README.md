# Solar Scorecard for EG4

[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-papac0rn-orange?logo=buy-me-a-coffee)](https://buymeacoffee.com/papac0rn)

**Is my solar paying off, and are my panels doing what they should?** This Windows program answers both, from your EG4
inverter's own data.

It downloads your history from the **EG4 Monitor Center**, keeps it on your computer, and turns it into one page: what
you've saved, when the system pays for itself, and how much sun your panels caught compared with how much they should have.

![The year page: money saved, payback, and where the energy went](images/report-top.png)

*All pictures here are from a made-up house.*

## What it shows

- **Money saved** by day, month and year, using the prices on your own electric bill.
- **Payback**: how much of the cost you've earned back, when it should be paid off, and how that compares with a bank CD.
- **Expected vs actual solar.** It learns how your panels normally do, looks up how sunny each day really was, and tells
  you when one array falls behind the others: a blown fuse, a bad connector, new shade.
- **Every month and day**: energy in and out, battery use, faults and warnings, and the same 22 health checks as
  [EG4 Solar Report for Home Assistant](https://github.com/papac0rn/ha-eg4-solar-report). Home Assistant isn't needed.
- **A permanent copy of your data.** EG4 deletes its old 5-minute data after a while. What you've downloaded stays yours.

<details><summary>More pictures</summary>

![Expected vs actual: the West array ran at half for most of August](images/expected-vs-actual.png)
![Payback](images/payback.png)
![One month](images/month.png)
</details>

## Will it work for me?

You need **Windows 10 or 11**, an EG4 inverter that shows up in the
[EG4 Monitor Center](https://monitor.eg4electronics.com), and your login for that website.

Good to know before you start:

- It was built and tested on one system, a FlexBOSS 21. Other EG4 hybrid inverters should work but haven't been tried.
  Please [open an issue](https://github.com/papac0rn/solar-scorecard-for-eg4/issues) and say how it went.
- **One inverter.** If you have two or more, you pick one. It does not add them together.
- **One price for electricity.** It can't do prices that change by time of day. Use your average.
- US 240 V systems.
- No Mac version yet.

## Install (about 10 minutes)

1. **Download it.** On this page, click the green **Code** button, then **Download ZIP**.
2. **Unzip it.** Right-click the file, choose **Extract All**, then **Extract**.
3. **Double-click `Install.bat`** in the new folder. Windows may say it protected your PC, because this is a small free
   program without a paid certificate. Click **More info**, then **Run anyway**.
   - If you don't have Python, a free program it needs, it offers to install it. Say yes.
   - It asks whether to update itself once a day. Yes is a good idea, because EG4 deletes old data.
4. **Fill in the setup window.** Have your electric bill handy. Only the last page (what the system cost) can wait.
5. **Let it download.** The first time can take 10 minutes or more. Then the report opens in your browser.

After that, click the **Solar Scorecard for EG4** icon on your desktop whenever you want to look.

![The setup window](images/setup.png)

**What you'll be asked:** your EG4 login; when the solar started; battery size; the direction and tilt of each group of
panels; your town or ZIP code; your electric price, credit and fixed charge; and, if you want payback, what you paid.

Each question is explained, with pictures, in the
**[Setup Guide](https://github.com/papac0rn/solar-scorecard-for-eg4/wiki/Setup-Guide)**.

**To change something later:** Start menu → **Solar Scorecard for EG4** → **Settings**. When your electric price changes,
enter the new price and the date it began. Older days keep the old price.

**To update to a new version:** download the new ZIP and run its `Install.bat`. Your settings and data stay.

**To remove it:** Start menu → **Solar Scorecard for EG4** → **Uninstall**. It asks before deleting your data.

## How sure are the numbers?

- **Savings** are your bill without solar minus your bill with it, worked out from the inverter's meters. They won't match
  the utility to the penny.
- **The payback date** needs about a year of data, so it stays hidden until then. It is a projection, not a promise. It
  assumes electricity goes up 2 % a year and doesn't count replacing an inverter.
- **Expected solar** needs at least 20 days without snow, and gets better over a year. On the test system it was within
  about 9 % on a typical day and 5 % over a week. It reliably catches an array that loses half its power. Small, slow
  losses such as dirt are harder to see.
- **Clipping** (solar lost because the inverter was at its limit) is an estimate, more likely low than high.

None of this is financial or electrical advice.

## Privacy

Everything stays on your computer, in `%LOCALAPPDATA%\SolarScorecard`. There is no account, no tracking and no server.

| It talks to | What it sends |
|---|---|
| EG4 Monitor Center | Your login, to download your data. It only reads; it can't change anything on your inverter. |
| [Open-Meteo](https://open-meteo.com) (weather) | The town or ZIP code you type, then a location rounded to about 5 miles. Leave the town blank and it sends nothing. |

The installer also downloads its parts from python.org and pypi.org. The password is kept in Windows Credential Manager,
the same place Windows keeps its own.

## If something goes wrong

- **"EG4 didn't accept that."** Try the same login on the [website](https://monitor.eg4electronics.com) first.
- **The download stopped.** Click the icon again. It carries on where it stopped.
- **More answers** are in the [wiki](https://github.com/papac0rn/solar-scorecard-for-eg4/wiki/Troubleshooting).
- **Anything else:** [open an issue](https://github.com/papac0rn/solar-scorecard-for-eg4/issues). Please don't post your
  password or serial number.

<details><summary>For developers</summary>

Plain Python 3.13+, Tk for the windows, no web framework.

```
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest tests
python -I tests/demo.py local 400 3        # a made-up house in local/
python -I app/main.py build
python -I app/main.py serve 8790           # http://127.0.0.1:8790
```

`app/engine` is a fixed copy of the checks from ha-eg4-solar-report; `tools/sync_engine.py` updates it. Settings are
plain JSON in `config\system.json` and `config\rates.json`.
</details>

## Credits

Weather data by [Open-Meteo.com](https://open-meteo.com) ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)).
EG4 access through [pylxpweb](https://pypi.org/project/pylxpweb/). MIT license.

Not made by, connected with, or endorsed by EG4 Electronics.
