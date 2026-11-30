"""Synthetic tests for bounded Telegram media extraction, separate author scope."""
from __future__ import annotations

import io
import json
from types import SimpleNamespace
import zipfile

import httpx
import pytest

from app_v2.adapters.coach_telegram import CoachTelegramClient, CoachTelegramError
from app_v2.repositories.coach_media_repo import CoachMediaRepository, MediaTask, _metadata
from app_v2.services.coach_media import (
    MediaProcessingError, CoachMediaProcessor, _docx_text, _image_mime, _bounded_text,
)


def task(*, author=1001, kind="voice", caption=None, direct=False, reply_to_human=False):
    return MediaTask(
        source_id=f"tgsrc:-100001:3:{author}:202",checksum="a"*64,
        chat_id=-100001,message_thread_id=3,author_user_id=author,
        telegram_message_id=author,telegram_update_id=author+10000,
        kind=kind,file_id="SyntheticFileId_123456789",
        details={"duration":20},caption=caption,direct=direct,
        reply_to_human=reply_to_human,lease_token="synthetic_lease",
    )


def test_photo_content_type_detection_rejects_unknown_payload():
    assert _image_mime(b"\xff\xd8\xff" + b"test")=="image/jpeg"
    assert _image_mime(b"\x89PNG\r\n\x1a\n"+b"test")=="image/png"
    with pytest.raises(MediaProcessingError,match="unsupported_image"):
        _image_mime(b"NOT_A_REAL_IMAGE")


def test_docx_extraction_is_bounded_and_never_extracts_zip_entries_to_disk():
    output=io.BytesIO()
    xml=('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
         '<w:body><w:p><w:t>Сделал полезный проект</w:t></w:p>'
         '<w:p><w:t>Проверил два этапа</w:t></w:p></w:body></w:document>')
    with zipfile.ZipFile(output,'w') as z:
        z.writestr("word/document.xml",xml)
    assert "Проверил два этапа" in _docx_text(output.getvalue())
    assert _bounded_text("А"*10000).endswith("[текст сокращён]")


def test_media_metadata_is_bounded_and_drops_untrusted_paths():
    normalized=SimpleNamespace(message={
        "document":{"file_id":"doc_test","file_name":"../../etc/passwd",
                    "mime_type":"application/pdf","file_size":100,
                    "thumbnail":{"file_id":"thumb-test"}}
    })
    result=_metadata(normalized,"document")
    assert "file_name" not in result
    assert result["mime_type"]=="application/pdf"
    assert result["thumbnail_file_id"]=="thumb-test"


def test_telegram_getfile_downloads_only_bounded_bytes_from_telegram_host():
    seen=[]
    def handler(request):
        seen.append(str(request.url))
        if request.method=="POST":
            assert request.url.host=="api.telegram.org"
            return httpx.Response(200,json={"ok":True,"result":{"file_size":5,"file_path":"voice/file_001.ogg"}})
        assert request.url.host=="api.telegram.org"
        return httpx.Response(200,content=b"abcde")
    client=CoachTelegramClient("1234567:synthetic_not_real_token_abc",client=httpx.Client(
        transport=httpx.MockTransport(handler),follow_redirects=False))
    data,path=client.download_file("file_id_synthetic",max_bytes=100)
    assert data==b"abcde" and path=="voice/file_001.ogg"
    assert len(seen)==2 and all("telegram.org" in url for url in seen)


@pytest.mark.parametrize("path",[
    "https://external.example/resource", "../etc/passwd", "/absolute/file.jpg",
    "folder/../../etc/passwd", "media?secret=1"
])
def test_telegram_rejects_unsafe_download_paths_without_leaking_credentials(path):
    def handler(request):
        return httpx.Response(200,json={"ok":True,"result":{"file_size":3,"file_path":path}})
    client=CoachTelegramClient("1234567:synthetic_not_real_token_abc",
        client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(CoachTelegramError) as caught:
        client.download_file("synthetic-id",max_bytes=100)
    assert caught.value.reason_code=="telegram_file_path_invalid"
    assert "synthetic_not_real_token" not in str(caught.value)


def test_telegram_rejects_oversized_file_before_download():
    seen=[]
    def handler(request):
        seen.append(request.method)
        return httpx.Response(200,json={"ok":True,"result":{"file_size":5_000_000,"file_path":"media/file.mp4"}})
    client=CoachTelegramClient("1234567:synthetic_not_real_token_abc",
        client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(CoachTelegramError,match="telegram_file_too_large"):
        client.download_file("synthetic-id",max_bytes=1000)
    assert seen==["POST"]


class FakeMediaRepo:
    def __init__(self, media):
        self.pending=list(media)
        self.finished=[]
        self.failed=[]
    def claim(self):return self.pending.pop(0) if self.pending else None
    def authorized(self,task):return True
    def finish(self,task,*,text,origin,mode=None):
        self.finished.append((task.author_user_id,text,origin,mode))
        return True
    def fail(self,task,reason,**kw):
        self.failed.append((task.author_user_id,reason))


def config():
    return SimpleNamespace(bot_username="arnys_bot",bot_user_id=2002,aliases=("арни",))


def test_two_authors_process_independently_instead_of_a_first_author_lock():
    first=task(author=1001,kind="voice")
    second=task(author=1002,kind="photo",caption="Арни, посмотри фото")
    repo=FakeMediaRepo([first,second])
    extractor=SimpleNamespace(extract=lambda media,**kw: (
        ("Я сегодня понял, почему проект тормозит: не успеваю выполнить план."
         if media.kind=="voice" else "Арни, посмотри фото. На снимке схема работ."),
         "speech" if media.kind=="voice" else "vision"))
    runner=CoachMediaProcessor(repo,config=config(),telegram=object(),extractor=extractor)
    assert runner.run_once() and runner.run_once() and not runner.run_once()
    assert [r[0] for r in repo.finished]==[1001,1002]
    assert [r[-1] for r in repo.finished]==["auto_report","direct"]
    assert repo.failed==[]


def test_human_reply_media_stays_saved_but_does_not_start_unsolicited_coaching():
    repo=FakeMediaRepo([task(author=1001,kind="voice",reply_to_human=True)])
    extractor=SimpleNamespace(extract=lambda media,**kw:
        ("Я сегодня понял, почему проект тормозит, и не успеваю выполнить план.","speech"))
    runner=CoachMediaProcessor(repo,config=config(),telegram=object(),extractor=extractor)
    assert runner.run_once()
    assert repo.finished[0][-1] is None
