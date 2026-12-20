#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KATY — upload the built short to Google Drive folder "KATY".

Auth (pick one, via env vars / GitHub secrets):
  A) Service account:  GDRIVE_SA_JSON
  B) OAuth refresh:    GDRIVE_CLIENT_ID, GDRIVE_CLIENT_SECRET, GDRIVE_REFRESH_TOKEN

Target folder: GDRIVE_FOLDER_ID (defaults to the KATY folder id below).
"""
import json, os

FOLDER_ID = os.environ.get("GDRIVE_FOLDER_ID", "12ggP8vGLhlDOQ1XG0oeKCu0p7xHDIG0p")
FILE_PATH = os.environ.get("KATY_VIDEO", "shorts/katy_short.mp4")
FILE_NAME = os.environ.get("KATY_VIDEO_NAME", "KATY - short.mp4")


def build_service():
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    sa = os.environ.get("GDRIVE_SA_JSON")
    if sa:
        info = json.loads(sa)
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/drive"]
        )
        return build("drive", "v3", credentials=creds)

    cid = os.environ.get("GDRIVE_CLIENT_ID")
    csec = os.environ.get("GDRIVE_CLIENT_SECRET")
    rtok = os.environ.get("GDRIVE_REFRESH_TOKEN")
    if cid and csec and rtok:
        from google.oauth2.credentials import Credentials
        creds = Credentials(
            None, refresh_token=rtok, client_id=cid, client_secret=csec,
            token_uri="https://oauth2.googleapis.com/token",
            scopes=["https://www.googleapis.com/auth/drive"],
        )
        return build("drive", "v3", credentials=creds)

    raise SystemExit(
        "No Drive credentials: set GDRIVE_SA_JSON or "
        "GDRIVE_CLIENT_ID/GDRIVE_CLIENT_SECRET/GDRIVE_REFRESH_TOKEN"
    )


def main():
    if not os.path.exists(FILE_PATH):
        raise SystemExit(f"missing video: {FILE_PATH}")

    from googleapiclient.http import MediaFileUpload

    svc = build_service()
    meta = {"name": FILE_NAME, "parents": [FOLDER_ID]}
    media = MediaFileUpload(FILE_PATH, mimetype="video/mp4", resumable=True)
    f = svc.files().create(body=meta, media_body=media, fields="id,name,webViewLink").execute()
    print("UPLOADED:", json.dumps(f, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
