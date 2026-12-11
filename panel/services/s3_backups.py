"""
S3-backed backups: multipart presigning for Wings and upload completion,
ported from PresignBackupUpload / CompleteBackup's S3 branch.

Only active when BACKUP_DRIVER=s3; requires the ``s3`` extra (boto3).
"""

import math

from django.conf import settings


def enabled() -> bool:
    return settings.BACKUPS["driver"] == "s3"


def _client():
    import boto3

    config = settings.BACKUPS
    return boto3.client(
        "s3",
        region_name=config["region"],
        endpoint_url=config["endpoint"] or None,
        aws_access_key_id=config["access_key"],
        aws_secret_access_key=config["secret_key"],
    )


def _key(backup) -> str:
    return f"{backup.server.uuid}/{backup.uuid}.tar.gz"


def presign_upload(backup, size: int) -> dict:
    """Create a multipart upload and presign one UploadPart URL per part."""
    config = settings.BACKUPS
    client = _client()

    upload = client.create_multipart_upload(
        Bucket=config["bucket"], Key=_key(backup), ContentType="application/x-gzip"
    )
    backup.upload_id = upload["UploadId"]
    backup.save(update_fields=["upload_id", "updated_at"])

    part_size = config["max_part_size"]
    parts = [
        client.generate_presigned_url(
            "upload_part",
            Params={
                "Bucket": config["bucket"],
                "Key": _key(backup),
                "UploadId": upload["UploadId"],
                "PartNumber": part_number,
            },
            ExpiresIn=config["presigned_url_lifespan"] * 60,
        )
        for part_number in range(1, max(1, math.ceil(size / part_size)) + 1)
    ]
    return {"parts": parts, "part_size": part_size}


def presign_download(backup) -> str:
    config = settings.BACKUPS
    return _client().generate_presigned_url(
        "get_object",
        Params={"Bucket": config["bucket"], "Key": _key(backup)},
        ExpiresIn=config["presigned_url_lifespan"] * 60,
    )


def complete_upload(backup, successful: bool, parts: list[dict] | None):
    """Finish (or abort) the multipart upload after Wings reports in."""
    if not backup.upload_id:
        if successful:
            raise RuntimeError("Cannot complete backup: no upload_id present.")
        return  # the upload may never have started

    config = settings.BACKUPS
    client = _client()
    if not successful:
        client.abort_multipart_upload(
            Bucket=config["bucket"], Key=_key(backup), UploadId=backup.upload_id
        )
        return

    if not parts:
        listed = client.list_parts(
            Bucket=config["bucket"], Key=_key(backup), UploadId=backup.upload_id
        )
        parts = [
            {"etag": part["ETag"], "part_number": part["PartNumber"]}
            for part in listed.get("Parts", [])
        ]
    client.complete_multipart_upload(
        Bucket=config["bucket"],
        Key=_key(backup),
        UploadId=backup.upload_id,
        MultipartUpload={
            "Parts": [
                {"ETag": part["etag"], "PartNumber": int(part["part_number"])}
                for part in parts
            ]
        },
    )
