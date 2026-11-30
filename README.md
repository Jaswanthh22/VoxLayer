# VoxLayer prototype

VoxLayer now includes a responsive landing page, a FastAPI prototype, and a Streamlit demo app.

## Streamlit demo

```bash
pip install -r requirements.txt
streamlit run streamlit_app.py
```

The Streamlit app includes a **Load demo data** button for an immediate walkthrough, plus multi-file upload for real Excel workbooks. Streamlit Community Cloud can deploy it directly with `streamlit_app.py` as the entrypoint. `render.yaml` is included for a Render deployment as well.

### Streamlit Community Cloud

1. Push this project to a GitHub repository.
2. Create a new app in Streamlit Community Cloud.
3. Select `streamlit_app.py` as the main file.
4. Add `GEMINI_API_KEY` in the app secrets only if Gemini-enriched answers are needed.

The demo works without an API key using local structured retrieval and RAG.

## Run the prototype

```bash
python3 -m uvicorn server:app --reload --port 8000
```

Then open <http://127.0.0.1:8000> and select **Open workspace**. Upload `.xlsx`, `.xlsm`, `.csv`, or `.tsv` files, then ask questions about the indexed data.

Click a file in the sidebar to preview it, get suggested questions, and limit questions to that file. **Ask all files** removes the limit. Uploading a file or loading the demo selects it automatically.

In Chrome or Edge, click the microphone button, or hold `Ctrl+Shift+Space` while speaking. The question is sent automatically when you pause (about 2 seconds) or release the shortcut. (The Mac `Fn` key also works where the browser exposes it; most do not.)

The prototype uses SQLite with FTS5 for row retrieval and a structured query layer for totals, averages, rankings, counts, filters, date ranges and comparisons. To enable Gemini answers, copy `.env.example` to `.env` and add a Google AI Studio key. It is loaded automatically. When Gemini is on, matching rows and results are sent to Google.

Then restart Streamlit or Uvicorn. The UI will show whether the AI API is enabled and will display API errors instead of silently hiding them.

Every response includes a grounded answer (plus an AI summary when Gemini is on) and the source file/sheet plus the rows or source scope used. Structured questions such as totals, top customers, and low inventory are calculated locally before any optional AI summarization.

The app accepts Wispr Flow transcripts in the question field and uses the browser Web Speech API as a convenience fallback when available.

## Tests

```bash
python3 -m unittest -v
```

Do not serve this folder with `python3 -m http.server`: that would expose `.env` and your database.
