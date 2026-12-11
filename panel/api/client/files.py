"""
/api/client/servers/{server}/files — a ViewSet of RPC actions proxying the
Wings file manager, plus signed JWT URLs for direct upload/download.
"""

from django.http import HttpResponse
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from panel.api.client.daemon import daemon_call
from panel.api.client.mixins import ServerScopedMixin
from panel.api.serializers.servers import FileObjectSerializer
from panel.core import activity
from panel.services import node_jwt
from panel.services.wings import FilesClient


class FileListInput(serializers.Serializer):
    directory = serializers.CharField(default="/")


class FilePathInput(serializers.Serializer):
    file = serializers.CharField()


class RootFilesInput(serializers.Serializer):
    root = serializers.CharField(default="/")
    files = serializers.ListField(child=serializers.JSONField(), allow_empty=False)


class CopyInput(serializers.Serializer):
    location = serializers.CharField()


class DecompressInput(serializers.Serializer):
    root = serializers.CharField(default="/")
    file = serializers.CharField()


class CreateFolderInput(serializers.Serializer):
    root = serializers.CharField(default="/")
    name = serializers.CharField()


class PullInput(serializers.Serializer):
    url = serializers.URLField()
    directory = serializers.CharField(default="/")
    filename = serializers.CharField(required=False, allow_null=True, default=None)
    use_header = serializers.BooleanField(required=False, allow_null=True, default=None)
    foreground = serializers.BooleanField(required=False, allow_null=True, default=None)


def _validated(serializer_class, data):
    serializer = serializer_class(data=data)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


class FileViewSet(ServerScopedMixin, viewsets.ViewSet):
    server_permissions = {
        "list_directory": "file.read",
        "contents": "file.read-content",
        "download": "file.read-content",
        "upload": "file.create",
        "write": "file.update",
        "rename": "file.update",
        "copy": "file.create",
        "compress": "file.archive",
        "decompress": "file.archive",
        "delete_files": "file.delete",
        "create_folder": "file.create",
        "chmod": "file.update",
        "pull": "file.create",
    }

    def _client(self) -> FilesClient:
        return FilesClient(self.server)

    @action(detail=False, methods=["get"], url_path="list")
    def list_directory(self, request, server_id=None):
        params = _validated(FileListInput, request.query_params)
        files = daemon_call(lambda: self._client().list_directory(params["directory"]))
        return Response(FileObjectSerializer(files, many=True).data)

    @action(detail=False, methods=["get"])
    def contents(self, request, server_id=None):
        params = _validated(FilePathInput, request.query_params)
        content = daemon_call(lambda: self._client().contents(params["file"]))
        activity.log_request(
            request, "server:file.read",
            subjects=[self.server], properties={"file": params["file"]},
        )
        return HttpResponse(content, content_type="text/plain")

    @action(detail=False, methods=["get"])
    def download(self, request, server_id=None):
        params = _validated(FilePathInput, request.query_params)
        token = node_jwt.file_download_token(self.server, request.user, params["file"])
        url = f"{self.server.node.connection_address}/download/file?token={token}"
        activity.log_request(
            request, "server:file.download",
            subjects=[self.server], properties={"file": params["file"]},
        )
        return Response({"url": url})

    @action(detail=False, methods=["get"])
    def upload(self, request, server_id=None):
        token = node_jwt.file_upload_token(self.server, request.user)
        url = f"{self.server.node.connection_address}/upload/file?token={token}"
        return Response({"url": url})

    @action(detail=False, methods=["post"])
    def write(self, request, server_id=None):
        params = _validated(FilePathInput, request.query_params)
        daemon_call(lambda: self._client().write(params["file"], request.body))
        activity.log_request(
            request, "server:file.write",
            subjects=[self.server], properties={"file": params["file"]},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["put"])
    def rename(self, request, server_id=None):
        data = _validated(RootFilesInput, request.data)
        daemon_call(lambda: self._client().rename(data["root"], data["files"]))
        activity.log_request(
            request, "server:file.rename",
            subjects=[self.server],
            properties={"directory": data["root"], "files": data["files"]},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["post"])
    def copy(self, request, server_id=None):
        data = _validated(CopyInput, request.data)
        daemon_call(lambda: self._client().copy(data["location"]))
        activity.log_request(
            request, "server:file.copy",
            subjects=[self.server], properties={"file": data["location"]},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["post"])
    def compress(self, request, server_id=None):
        data = _validated(RootFilesInput, request.data)
        result = daemon_call(lambda: self._client().compress(data["root"], data["files"]))
        activity.log_request(
            request, "server:file.compress",
            subjects=[self.server],
            properties={"directory": data["root"], "files": data["files"]},
        )
        return Response(FileObjectSerializer(result).data)

    @action(detail=False, methods=["post"])
    def decompress(self, request, server_id=None):
        data = _validated(DecompressInput, request.data)
        daemon_call(lambda: self._client().decompress(data["root"], data["file"]))
        activity.log_request(
            request, "server:file.decompress",
            subjects=[self.server],
            properties={"directory": data["root"], "file": data["file"]},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["post"], url_path="delete")
    def delete_files(self, request, server_id=None):
        data = _validated(RootFilesInput, request.data)
        daemon_call(lambda: self._client().delete(data["root"], data["files"]))
        activity.log_request(
            request, "server:file.delete",
            subjects=[self.server],
            properties={"directory": data["root"], "files": data["files"]},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["post"], url_path="create-folder")
    def create_folder(self, request, server_id=None):
        data = _validated(CreateFolderInput, request.data)
        daemon_call(lambda: self._client().create_directory(data["name"], data["root"]))
        activity.log_request(
            request, "server:file.create-directory",
            subjects=[self.server],
            properties={"directory": data["root"], "name": data["name"]},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["post"])
    def chmod(self, request, server_id=None):
        data = _validated(RootFilesInput, request.data)
        daemon_call(lambda: self._client().chmod(data["root"], data["files"]))
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["post"])
    def pull(self, request, server_id=None):
        data = _validated(PullInput, request.data)
        daemon_call(
            lambda: self._client().pull(
                data["url"],
                data["directory"],
                file_name=data["filename"],
                use_header=data["use_header"],
                foreground=data["foreground"],
            )
        )
        activity.log_request(
            request, "server:file.pull",
            subjects=[self.server],
            properties={"directory": data["directory"], "url": data["url"]},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)
