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
    def governed_receipt(self,task):return True
    def cancel_unverified(self,task):self.failed.append((task.author_user_id,"governor_unverified"))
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



def test_image_responses_payload_is_inline_bounded_and_does_not_store_provider_history():
    from app_v2.services.coach_ai import OpenAIResponsesProvider
    seen=[]
    def handler(request):
        data=json.loads(request.content)
        seen.append(data)
        return httpx.Response(200,json={
            "model":"synthetic-model","status":"completed",
            "usage":{"input_tokens":200,"output_tokens":40},
            "output":[{"type":"message","content":[{"type":"output_text",
                     "text":'{"text":"На изображении таблица с двумя строками."}'}]}],
        })
    provider=OpenAIResponsesProvider("synthetic-secret",transport=httpx.MockTransport(handler))
    response=provider.complete_media_json(
        model="synthetic-model",instructions="Опиши видимое содержимое.",
        assets=[("image/jpeg",b"\xff\xd8\xffTEST_BYTES","photo.jpg")],
        max_output_tokens=256,timeout_seconds=10)
    assert response.status=="completed" and response.input_tokens==200
    assert len(seen)==1
    assert seen[0]["store"] is False and seen[0]["tools"]==[]
    assert "previous_response_id" not in seen[0]
    assert seen[0]["input"][0]["content"][1]["image_url"].startswith("data:image/jpeg;base64,")
    assert "telegram.org" not in json.dumps(seen[0])


def test_bounded_synthetic_video_frame_decoder_can_extract_real_frames(tmp_path):
    from app_v2.services.coach_media import _video_parts
    import subprocess
    from pathlib import Path
    ffmpeg=pytest.importorskip("imageio_ffmpeg").get_ffmpeg_exe()
    target=tmp_path/"sample.mp4"
    cmd=[ffmpeg,"-nostdin","-y","-hide_banner","-loglevel","error",
         "-f","lavfi","-i","color=c=red:s=160x120:r=2",
         "-t","3","-c:v","mpeg4","-pix_fmt","yuv420p",str(target)]
    subprocess.run(cmd,check=True,stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL,timeout=15)
    frames,audio=_video_parts(target.read_bytes())
    assert frames and len(frames)<=3
    assert all(mime=="image/jpeg" and data.startswith(b"\xff\xd8")
               for mime,data,_ in frames)
    assert audio is None  # This intentionally synthetic video has no soundtrack.


def test_transcription_reserves_cost_before_network_call_and_counts_duration():
    from app_v2.services.coach_media import MediaExtractor
    from app_v2.coach_config import CoachConfig
    from app_v2.services.coach_ai import ProviderResponse

    class Budget:
        def __init__(self):
            self.events=[]
        def reserve(self,**kw):
            self.events.append(("reserve",kw))
        def reconcile(self,op,**kw):
            self.events.append(("reconcile",kw))
            return kw["tool_cost_microusd"]
        def mark_uncertain(self,op,**kw):
            self.events.append(("uncertain",kw))

    class Provider:
        def complete_media_json(self,**kw):
            return ProviderResponse('{"text":"Файл"}',100,50,"synthetic-model")
    budget=Budget()
    def handler(request):
        assert budget.events and budget.events[0][0]=="reserve"
        assert request.url.path=="/v1/audio/transcriptions"
        return httpx.Response(200,json={"text":"Я закончил важную задачу.",
             "usage":{"type":"duration","seconds":4}})
    config=CoachConfig(ai_enabled=True,openai_api_key="synthetic-openai-key",
        ai_model="synthetic-model",ai_budget_mode="observe",
        input_price_microusd_per_million=1_000_000,
        output_price_microusd_per_million=2_000_000,
        max_input_tokens=80_000,max_output_tokens=800,ai_timeout_seconds=20)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        extractor=MediaExtractor(config=config,provider=Provider(),
                                 budget=budget,client=client)
        result=extractor._transcribe(task(),b"OggS\x00SYNTHETIC",extension=".ogg")
    assert result=="Я закончил важную задачу."
    assert [event for event,_ in budget.events]==["reserve","reconcile"]
    assert budget.events[-1][1]["tool_cost_microusd"]==300
    assert budget.events[0][1]["purpose"]=="media_transcription"


def test_photo_without_caption_is_indexed_without_uninvited_coaching():
    repo=FakeMediaRepo([task(author=1003,kind="photo")])
    extractor=SimpleNamespace(extract=lambda media,**kw: (
        "[Описание изображения]\nНа рисунке две таблицы и схема рабочих процессов.","vision"))
    runner=CoachMediaProcessor(repo,config=config(),telegram=object(),extractor=extractor)
    assert runner.run_once()
    assert repo.finished and repo.finished[0][-1] is None


def test_spoken_mention_arny_in_voice_routes_to_direct_response():
    repo=FakeMediaRepo([task(author=1003,kind="voice")])
    extractor=SimpleNamespace(extract=lambda media,**kw: (
        "[Распознанная речь из вложения; говорящий не идентифицирован.]\n"
        "Арни, как лучше организовать мои задачи на завтра?","speech"))
    runner=CoachMediaProcessor(repo,config=config(),telegram=object(),extractor=extractor)
    assert runner.run_once()
    assert repo.finished and repo.finished[0][-1]=="direct"


def test_image_ai_is_reserved_before_any_provider_transport_and_reconciled():
    from app_v2.services.coach_ai import CoachAI, CoachAIConfig, ProviderResponse
    class Ledger:
        def __init__(self):self.calls=[]
        def reserve(self,**kw):self.calls.append(("reserved",kw))
        def reconcile(self,operation_id,**kw):
            self.calls.append(("settled",kw))
            return 99
        def mark_uncertain(self,*args,**kw):self.calls.append(("uncertain",kw))
    class Vision:
        def __init__(self,ledger):self.ledger=ledger
        def complete_media_json(self,**kwargs):
            assert self.ledger.calls[0][0]=="reserved"
            assert len(kwargs["assets"])==1
            return ProviderResponse('{"text":"На снимке два этапа работы."}',100,50,"synthetic-model")
    ledger=Ledger()
    cfg=CoachAIConfig("synthetic-model",None,80_000,500,1_000_000,2_000_000,10,
                      budget_mode="observe")
    ai=CoachAI(ledger,Vision(ledger),cfg)
    result=ai.request_media_json(
        operation_id="media-test:photo-1",purpose="media_vision",
        instructions="Опиши видимое, без домыслов.",
        assets=[("image/jpeg",b"\xff\xd8\xff" + b"a"*100,"photo.jpg")])
    assert result.parsed["text"]=="На снимке два этапа работы."
    assert [event for event,_ in ledger.calls]==["reserved","settled"]
    assert ledger.calls[0][1]["max_output_tokens"]==500
    assert ledger.calls[-1][1]["input_tokens"]==100


def test_governed_media_never_invites_itself_but_keeps_explicit_requests():
    first=task(author=1001,kind="voice")
    second=task(author=1002,kind="photo",caption="Арни, прочитай подпись",direct=True)
    third=task(author=1003,kind="voice",caption="Арни, расшифруй",direct=True)
    cfg=config()
    cfg.governor_chat_id=first.chat_id
    cfg.governor_room_topic_id=first.message_thread_id+1
    repo=FakeMediaRepo([first,second,third])
    extractor=SimpleNamespace(extract=lambda media,**kw: (
        "Я сегодня заметил, что рабочий план нужно уточнить." if media.author_user_id==1001
        else "На снимке схема." if media.author_user_id==1002
        else "[Распознанная речь]\nСпасибо!",
        "vision" if media.kind=="photo" else "speech"))
    runner=CoachMediaProcessor(repo,config=cfg,telegram=object(),extractor=extractor)
    assert runner.run_once() and runner.run_once() and runner.run_once()
    assert [r[-1] for r in repo.finished]==[None,"direct","direct"]
    assert repo.failed==[]


def test_governed_media_rejects_old_direct_before_extraction():
    item=task(kind="photo",caption="Арни, посмотри",direct=True)
    repo=FakeMediaRepo([item])
    repo.governed_receipt=lambda task: False
    cfg=config()
    cfg.governor_chat_id=item.chat_id
    cfg.governor_room_topic_id=item.message_thread_id
    runner=CoachMediaProcessor(repo,config=cfg,telegram=object(),
        extractor=SimpleNamespace(extract=lambda *a,**kw:pytest.fail("legacy media extracted")))
    assert runner.run_once()
    assert repo.failed==[(item.author_user_id,"governor_unverified")] and not repo.finished
