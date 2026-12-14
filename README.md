# syllabus-pull

Pulls course syllabi from Canvas (Distance Education or Career Edge) and saves them as PDFs. Pull by student or by course.

## Setup

You only need to do this once. Run the commands in a terminal opened in the project folder.

1. Get the project:

   ```sh
   git clone https://github.com/Unity-Environmental-University/syllabus-pull.git
   cd syllabus-pull
   ```

2. Install [uv](https://docs.astral.sh/uv/), which handles Python and the project's dependencies. Then open a new terminal so it's picked up.

3. Install the project and the browser it uses to print PDFs (this can take a few minutes):

   ```sh
   uv sync
   uv run playwright install chromium
   ```

4. Create a Canvas access token for each instance you'll use (Canvas: Account → Settings → Approved Integrations → New Access Token). Copy it right away, since Canvas only shows it once, and treat it like a password.

5. Copy `.env.example` to `.env` and paste each token after the `=`, with no spaces or quotes:

   ```
   DISTANCE_ED_TOKEN=...
   CAREER_EDGE_TOKEN=...
   ```

## Usage

```sh
uv run main.py
```

Pick the Canvas instance, then pull by student (name, ID or username) or by course (IDs or names, comma separated).

## Output

- One syllabus: `syllabi/<Course Name> (<id>).pdf`
- Multiple: `syllabi/<date>_<time>/` with each PDF plus a zip of them all

## Login

The tool tries to log in with your token automatically. If that fails, a browser window opens: log in to Canvas, then press Enter in the terminal. The session is saved in `.playwright-state/` for next time.
