# -*- coding: utf-8 -*-
"""ClearOps — attachment file storage, kept outside the database (FR-ATT).

Local: the uploads/ folder. Vercel: a *private* Vercel Blob store, because a
serverless function has no persistent disk. Either way a file is only ever
served through the download route, after the task permission check.
"""
import io
import os
from flask import current_app, send_file, send_from_directory

BLOB_PREFIX = 'attachments/'


def _blob():
    from vercel.blob import sync
    return sync


def save(file_storage, key):
    """Store an uploaded file under `key`; returns its size in bytes."""
    if current_app.config['BLOB_STORAGE']:
        data = file_storage.read()
        _blob().put_blob(BLOB_PREFIX + key, data, access='private',
                         content_type=file_storage.mimetype or None)
        return len(data)
    path = os.path.join(current_app.config['UPLOAD_DIR'], key)
    file_storage.save(path)
    return os.path.getsize(path)


def download_response(key, filename):
    if current_app.config['BLOB_STORAGE']:
        result = _blob().get_blob(BLOB_PREFIX + key, access='private')
        return send_file(io.BytesIO(result.body), as_attachment=True,
                         download_name=filename,
                         mimetype=result.metadata.content_type or 'application/octet-stream')
    return send_from_directory(current_app.config['UPLOAD_DIR'], key,
                               as_attachment=True, download_name=filename)
