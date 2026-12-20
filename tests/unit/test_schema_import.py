from videoqa.api.schemas import TurnRequest, VideoUploadResponse


def test_turn_request_defaults():
    request = TurnRequest(question="what happens?")
    assert request.max_tokens == 256
    assert request.stream is True


def test_video_response_schema():
    response = VideoUploadResponse(
        video_id="vid_test",
        path="/tmp/test.mp4",
        filename="test.mp4",
        size_bytes=1,
        duration_ms=1000,
        width=640,
        height=360,
        fps=25.0,
        codec="h264",
        status="ready",
    )
    assert response.status.value == "ready"
