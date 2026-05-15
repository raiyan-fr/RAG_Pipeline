"""
Google Drive upload service for auto-backup of translated corpus.
"""

from pathlib import Path
from typing import Optional
from datetime import datetime


class GoogleDriveUploader:
    """Upload translated corpus to Google Drive."""

    def __init__(self, config, logger):
        self.config = config
        self.log = logger
        self.service = None
        self.credentials_path = getattr(config, 'gdrive_credentials', None)
        self.folder_id = getattr(config, 'gdrive_folder_id', None)

        if self.credentials_path and self.folder_id:
            self._init_client()
        else:
            self.log.warning("Google Drive not configured - set gdrive_credentials and gdrive_folder_id")

    def _init_client(self):
        """Initialize Google Drive API client."""
        try:
            from google.oauth2 import service_account
            from googleapiclient.discovery import build

            credentials = service_account.Credentials.from_service_account_file(
                self.credentials_path,
                scopes=['https://www.googleapis.com/auth/drive.file']
            )
            self.service = build('drive', 'v3', credentials=credentials)
            self.log.info(f"Google Drive initialized with credentials: {self.credentials_path}")
        except Exception as e:
            self.log.error(f"Failed to initialize Google Drive: {e}")
            self.service = None

    def upload_folder(self, local_folder: str, subfolder_name: str = None) -> bool:
        """Upload entire folder to Google Drive."""
        if not self.service:
            self.log.error("Google Drive not initialized")
            return False

        local_path = Path(local_folder)
        if not local_path.exists():
            self.log.error(f"Local folder not found: {local_folder}")
            return False

        # Create subfolder name if not provided
        if not subfolder_name:
            subfolder_name = f"corpus_{datetime.now().strftime('%Y%m%d_%H%M%S')}"

        try:
            # Create folder in Drive
            folder_id = self._create_folder(subfolder_name, self.folder_id)
            if not folder_id:
                return False

            self.log.info(f"Uploading to Drive folder: {subfolder_name}")

            # Upload all files preserving structure
            uploaded = 0
            failed = 0

            for file_path in local_path.rglob("*"):
                if file_path.is_file():
                    # Calculate relative path
                    rel_path = file_path.relative_to(local_path)

                    # Create parent folders in Drive
                    parent_id = self._ensure_folder_path(rel_path.parent, folder_id)

                    # Upload file
                    if self._upload_file(file_path, parent_id):
                        uploaded += 1
                    else:
                        failed += 1

            self.log.info(f"Upload complete: {uploaded} files uploaded, {failed} failed")
            return failed == 0

        except Exception as e:
            self.log.error(f"Upload failed: {e}")
            return False

    def _create_folder(self, name: str, parent_id: str = None) -> Optional[str]:
        """Create a folder in Google Drive."""
        folder_metadata = {
            'name': name,
            'mimeType': 'application/vnd.google-apps.folder'
        }
        if parent_id:
            folder_metadata['parents'] = [parent_id]

        try:
            result = self.service.files().create(
                body=folder_metadata,
                fields='id'
            ).execute()
            return result.get('id')
        except Exception as e:
            self.log.error(f"Failed to create folder: {e}")
            return None

    def _ensure_folder_path(self, relative_path: Path, parent_id: str) -> str:
        """Ensure all folders in path exist, return final folder ID."""
        current_parent = parent_id

        for part in relative_path.parts:
            # Check if folder exists
            query = f"name='{part}' and '{current_parent}' in parents and mimeType='application/vnd.google-apps.folder'"
            result = self.service.files().list(
                q=query,
                spaces='drive',
                fields='files(id, name)'
            ).execute()

            files = result.get('files', [])
            if files:
                current_parent = files[0]['id']
            else:
                # Create folder
                current_parent = self._create_folder(part, current_parent)
                if not current_parent:
                    return parent_id  # Fallback

        return current_parent

    def _upload_file(self, file_path: Path, parent_id: str) -> bool:
        """Upload a single file to Google Drive."""
        try:
            file_metadata = {
                'name': file_path.name,
                'parents': [parent_id]
            }

            media = self.service.files().create(
                body=file_metadata,
                media_body=file_path,
                fields='id'
            )
            media.execute()
            return True
        except Exception as e:
            self.log.warning(f"Failed to upload {file_path.name}: {e}")
            return False
