#include <windows.h>
#include <windowsx.h>
#include <commctrl.h>
#include <shlobj.h>
#include <shellapi.h>
#include <mfapi.h>
#include <mfidl.h>
#include <mfreadwrite.h>
#include <mferror.h>
#include <d3d11.h>
#include <d3d11_4.h>
#include <dxgi1_2.h>
#include <wrl/client.h>

#include <string>
#include <vector>
#include <mutex>
#include <atomic>
#include <thread>
#include <chrono>
#include <cstdio>

using Microsoft::WRL::ComPtr;

#define WM_TRAYICON (WM_USER + 1)
#define WM_STATUS_UPDATE (WM_USER + 2)
#define WM_AUTO_SPLIT (WM_USER + 3)
#define ID_HOTKEY_F12 1001
#define ID_TIMER_SPLIT 1002

enum ControlIDs {
    IDC_CAM_COMBO = 101,
    IDC_REFRESH_BTN,
    IDC_RES_COMBO,
    IDC_REC_BTN,
    IDC_STATUS_LBL,
    IDC_AUDIO_CHK,
    IDC_MIC_COMBO,
    IDC_SPLIT_COMBO,
    IDC_AFTER_COMBO,
    IDC_OPEN_DIR_BTN,
    IDC_CHG_DIR_BTN,
    IDC_FOLDER_LBL,
    IDC_STARTUP_CHK,
    IDC_PREVIEW_PANEL,
    IDM_TRAY_OPEN = 201,
    IDM_TRAY_REC,
    IDM_TRAY_EXIT
};

struct DeviceItem {
    std::wstring name;
    std::wstring symLink;
};

class RecorderEngine {
public:
    HWND hwndMain = nullptr;
    HWND hwndPreview = nullptr;

    ComPtr<ID3D11Device> d3dDevice;
    ComPtr<ID3D11DeviceContext> d3dContext;
    ComPtr<IMFDXGIDeviceManager> dxgiManager;
    UINT resetToken = 0;

    ComPtr<IDXGISwapChain1> swapChain;
    ComPtr<ID3D11RenderTargetView> rtv;
    ComPtr<ID3D11VideoDevice> videoDevice;
    ComPtr<ID3D11VideoContext> videoContext;
    ComPtr<ID3D11VideoProcessorEnumerator> vpEnum;
    ComPtr<ID3D11VideoProcessor> videoProcessor;
    UINT vpInW = 0, vpInH = 0;

    std::mutex engineMutex;
    ComPtr<IMFSourceReader> videoReader;
    ComPtr<IMFSourceReader> audioReader;
    ComPtr<IMFSinkWriter> sinkWriter;

    DWORD videoStreamIdx = 0;
    DWORD audioStreamIdx = 0;
    UINT32 camWidth = 1920;
    UINT32 camHeight = 1080;
    UINT32 camFpsNum = 30;
    UINT32 camFpsDen = 1;

    std::atomic<bool> running{false};
    std::atomic<bool> isRecording{false};
    std::atomic<int> sessionGen{0};
    LONGLONG recBaseTime = -1;
    std::thread captureThread;
    std::thread audioThread;

    bool InitD3D11(HWND previewHwnd) {
        hwndPreview = previewHwnd;
        UINT flags = D3D11_CREATE_DEVICE_BGRA_SUPPORT | D3D11_CREATE_DEVICE_VIDEO_SUPPORT;
        D3D_FEATURE_LEVEL levels[] = { D3D_FEATURE_LEVEL_11_1, D3D_FEATURE_LEVEL_11_0 };
        D3D_FEATURE_LEVEL outLevel;

        HRESULT hr = D3D11CreateDevice(
            nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, flags,
            levels, ARRAYSIZE(levels), D3D11_SDK_VERSION,
            &d3dDevice, &outLevel, &d3dContext
        );
        if (FAILED(hr)) return false;

        ComPtr<ID3D11Multithread> mt;
        if (SUCCEEDED(d3dDevice.As(&mt))) mt->SetMultithreadProtected(TRUE);

        hr = MFCreateDXGIDeviceManager(&resetToken, &dxgiManager);
        if (FAILED(hr)) return false;
        hr = dxgiManager->ResetDevice(d3dDevice.Get(), resetToken);
        if (FAILED(hr)) return false;

        ComPtr<IDXGIDevice> dxgiDevice;
        ComPtr<IDXGIAdapter> adapter;
        ComPtr<IDXGIFactory2> factory;
        d3dDevice.As(&dxgiDevice);
        dxgiDevice->GetAdapter(&adapter);
        adapter->GetParent(IID_PPV_ARGS(&factory));

        DXGI_SWAP_CHAIN_DESC1 scDesc = {};
        scDesc.Width = 854;
        scDesc.Height = 480;
        scDesc.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        scDesc.SampleDesc.Count = 1;
        scDesc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
        scDesc.BufferCount = 2;
        scDesc.SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD;

        hr = factory->CreateSwapChainForHwnd(d3dDevice.Get(), hwndPreview, &scDesc, nullptr, nullptr, &swapChain);
        if (FAILED(hr)) return false;

        ComPtr<ID3D11Texture2D> backBuffer;
        swapChain->GetBuffer(0, IID_PPV_ARGS(&backBuffer));
        d3dDevice->CreateRenderTargetView(backBuffer.Get(), nullptr, &rtv);

        d3dDevice.As(&videoDevice);
        d3dContext.As(&videoContext);
        return true;
    }

    void RenderTextureToPreview(ID3D11Texture2D* srcTex, UINT subresource) {
        if (!srcTex || !videoDevice || !videoContext || !swapChain) return;

        D3D11_TEXTURE2D_DESC desc;
        srcTex->GetDesc(&desc);

        if (!videoProcessor || vpInW != desc.Width || vpInH != desc.Height) {
            vpEnum.Reset();
            videoProcessor.Reset();
            D3D11_VIDEO_PROCESSOR_CONTENT_DESC contentDesc = {};
            contentDesc.InputFrameFormat = D3D11_VIDEO_FRAME_FORMAT_PROGRESSIVE;
            contentDesc.InputWidth = desc.Width;
            contentDesc.InputHeight = desc.Height;
            contentDesc.OutputWidth = 854;
            contentDesc.OutputHeight = 480;
            contentDesc.Usage = D3D11_VIDEO_USAGE_PLAYBACK_NORMAL;

            if (SUCCEEDED(videoDevice->CreateVideoProcessorEnumerator(&contentDesc, &vpEnum))) {
                videoDevice->CreateVideoProcessor(vpEnum.Get(), 0, &videoProcessor);
                vpInW = desc.Width;
                vpInH = desc.Height;
            }
        }
        if (!videoProcessor || !vpEnum) return;

        ComPtr<ID3D11Texture2D> backBuffer;
        swapChain->GetBuffer(0, IID_PPV_ARGS(&backBuffer));

        D3D11_VIDEO_PROCESSOR_INPUT_VIEW_DESC inViewDesc = {};
        inViewDesc.FourCC = 0;
        inViewDesc.ViewDimension = D3D11_VPIV_DIMENSION_TEXTURE2D;
        inViewDesc.Texture2D.MipSlice = 0;
        inViewDesc.Texture2D.ArraySlice = subresource;

        ComPtr<ID3D11VideoProcessorInputView> inView;
        if (FAILED(videoDevice->CreateVideoProcessorInputView(srcTex, vpEnum.Get(), &inViewDesc, &inView))) return;

        D3D11_VIDEO_PROCESSOR_OUTPUT_VIEW_DESC outViewDesc = {};
        outViewDesc.ViewDimension = D3D11_VPOV_DIMENSION_TEXTURE2D;

        ComPtr<ID3D11VideoProcessorOutputView> outView;
        if (FAILED(videoDevice->CreateVideoProcessorOutputView(backBuffer.Get(), vpEnum.Get(), &outViewDesc, &outView))) return;

        D3D11_VIDEO_PROCESSOR_STREAM stream = {};
        stream.Enable = TRUE;
        stream.pInputSurface = inView.Get();

        videoContext->VideoProcessorBlt(videoProcessor.Get(), outView.Get(), 0, 1, &stream);
        swapChain->Present(0, 0);
    }

    static std::vector<DeviceItem> EnumerateDevices(GUID sourceType) {
        std::vector<DeviceItem> list;
        ComPtr<IMFAttributes> attr;
        if (FAILED(MFCreateAttributes(&attr, 1))) return list;
        attr->SetGUID(MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE, sourceType);

        IMFActivate** ppDevices = nullptr;
        UINT32 count = 0;
        if (SUCCEEDED(MFEnumDeviceSources(attr.Get(), &ppDevices, &count))) {
            for (UINT32 i = 0; i < count; i++) {
                WCHAR* name = nullptr;
                WCHAR* link = nullptr;
                UINT32 cch = 0;
                DeviceItem item;
                if (SUCCEEDED(ppDevices[i]->GetAllocatedString(MF_DEVSOURCE_ATTRIBUTE_FRIENDLY_NAME, &name, &cch))) {
                    item.name = name;
                    CoTaskMemFree(name);
                }
                GUID linkKey = (sourceType == MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_VIDCAP_GUID)
                    ? MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_VIDCAP_SYMBOLIC_LINK
                    : MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_AUDCAP_SYMBOLIC_LINK;
                if (SUCCEEDED(ppDevices[i]->GetAllocatedString(linkKey, &link, &cch))) {
                    item.symLink = link;
                    CoTaskMemFree(link);
                }
                if (!item.name.empty()) list.push_back(item);
                ppDevices[i]->Release();
            }
            CoTaskMemFree(ppDevices);
        }
        return list;
    }

    void PostStatus(const std::wstring& text, COLORREF color) {
        auto* payload = new std::pair<std::wstring, COLORREF>(text, color);
        PostMessage(hwndMain, WM_STATUS_UPDATE, 0, reinterpret_cast<LPARAM>(payload));
    }

    bool OpenCamera(const std::wstring& symLink, UINT32 reqW, UINT32 reqH) {
        int gen = ++sessionGen;
        running = false;
        if (captureThread.joinable()) captureThread.join();

        std::lock_guard<std::mutex> lock(engineMutex);
        videoReader.Reset();

        if (symLink.empty()) {
            PostStatus(L"No camera selected", RGB(220, 38, 38));
            return false;
        }

        PostStatus(L"Connecting...", RGB(37, 99, 235));

        ComPtr<IMFAttributes> srcAttr;
        MFCreateAttributes(&srcAttr, 2);
        srcAttr->SetGUID(MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE, MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_VIDCAP_GUID);
        srcAttr->SetString(MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_VIDCAP_SYMBOLIC_LINK, symLink.c_str());

        ComPtr<IMFMediaSource> source;
        if (FAILED(MFCreateDeviceSource(srcAttr.Get(), &source))) {
            PostStatus(L"Camera busy or inactive", RGB(220, 38, 38));
            return false;
        }

        ComPtr<IMFAttributes> readerAttr;
        MFCreateAttributes(&readerAttr, 3);
        readerAttr->SetUnknown(MF_SOURCE_READER_D3D_MANAGER, dxgiManager.Get());
        readerAttr->SetUINT32(MF_SOURCE_READER_ENABLE_ADVANCED_VIDEO_PROCESSING, TRUE);
        readerAttr->SetUINT32(MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS, TRUE);

        if (FAILED(MFCreateSourceReaderFromMediaSource(source.Get(), readerAttr.Get(), &videoReader))) {
            PostStatus(L"Failed to create reader", RGB(220, 38, 38));
            return false;
        }

        ComPtr<IMFMediaType> chosenType;
        UINT32 bestW = 0, bestH = 0, bestNum = 30, bestDen = 1;

        for (DWORD idx = 0; ; idx++) {
            ComPtr<IMFMediaType> nativeType;
            if (FAILED(videoReader->GetNativeMediaType(MF_SOURCE_READER_FIRST_VIDEO_STREAM, idx, &nativeType))) break;

            UINT32 w = 0, h = 0, num = 30, den = 1;
            MFGetAttributeSize(nativeType.Get(), MF_MT_FRAME_SIZE, &w, &h);
            MFGetAttributeRatio(nativeType.Get(), MF_MT_FRAME_RATE, &num, &den);

            if (reqW > 0 && reqH > 0) {
                if (w == reqW && h == reqH) {
                    chosenType = nativeType;
                    bestW = w; bestH = h; bestNum = num; bestDen = den;
                    break;
                }
            } else {
                if (w * h > bestW * bestH || (w * h == bestW * bestH && num > bestNum)) {
                    chosenType = nativeType;
                    bestW = w; bestH = h; bestNum = num; bestDen = den;
                }
            }
        }

        if (chosenType) {
            videoReader->SetCurrentMediaType(MF_SOURCE_READER_FIRST_VIDEO_STREAM, nullptr, chosenType.Get());
        }

        ComPtr<IMFMediaType> outType;
        MFCreateMediaType(&outType);
        outType->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Video);
        outType->SetGUID(MF_MT_SUBTYPE, MFVideoFormat_NV12);
        if (bestW > 0 && bestH > 0) {
            MFSetAttributeSize(outType.Get(), MF_MT_FRAME_SIZE, bestW, bestH);
            MFSetAttributeRatio(outType.Get(), MF_MT_FRAME_RATE, bestNum, bestDen);
        }
        videoReader->SetCurrentMediaType(MF_SOURCE_READER_FIRST_VIDEO_STREAM, nullptr, outType.Get());

        ComPtr<IMFMediaType> actualType;
        if (SUCCEEDED(videoReader->GetCurrentMediaType(MF_SOURCE_READER_FIRST_VIDEO_STREAM, &actualType))) {
            MFGetAttributeSize(actualType.Get(), MF_MT_FRAME_SIZE, &camWidth, &camHeight);
            MFGetAttributeRatio(actualType.Get(), MF_MT_FRAME_RATE, &camFpsNum, &camFpsDen);
        }

        running = true;
        captureThread = std::thread(&RecorderEngine::VideoLoop, this, gen);
        PostStatus(L"Live (" + std::to_wstring(camWidth) + L"x" + std::to_wstring(camHeight) + L")", RGB(22, 163, 74));
        return true;
    }

    void VideoLoop(int gen) {
        CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        while (running && gen == sessionGen) {
            DWORD streamIdx = 0, flags = 0;
            LONGLONG timestamp = 0;
            ComPtr<IMFSample> sample;

            HRESULT hr;
            {
                std::lock_guard<std::mutex> lock(engineMutex);
                if (!videoReader) break;
                hr = videoReader->ReadSample(MF_SOURCE_READER_FIRST_VIDEO_STREAM, 0, &streamIdx, &flags, &timestamp, &sample);
            }

            if (FAILED(hr) || (flags & MF_SOURCE_READERF_ENDOFSTREAM)) {
                std::this_thread::sleep_for(std::chrono::milliseconds(10));
                continue;
            }
            if (!sample) continue;

            ComPtr<IMFMediaBuffer> buffer;
            if (SUCCEEDED(sample->GetBufferByIndex(0, &buffer))) {
                ComPtr<IMFDXGIBuffer> dxgiBuf;
                if (SUCCEEDED(buffer.As(&dxgiBuf))) {
                    ComPtr<ID3D11Texture2D> tex;
                    UINT subres = 0;
                    if (SUCCEEDED(dxgiBuf->GetResource(IID_PPV_ARGS(&tex))) && SUCCEEDED(dxgiBuf->GetSubresourceIndex(&subres))) {
                        RenderTextureToPreview(tex.Get(), subres);
                    }
                }
            }

            if (isRecording) {
                std::lock_guard<std::mutex> lock(engineMutex);
                if (sinkWriter) {
                    if (recBaseTime < 0) recBaseTime = timestamp;
                    LONGLONG adjTime = timestamp - recBaseTime;
                    if (adjTime < 0) adjTime = 0;
                    sample->SetSampleTime(adjTime);
                    sinkWriter->WriteSample(videoStreamIdx, sample.Get());
                }
            }
        }
        CoUninitialize();
    }

    void AudioLoop(int gen) {
        CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        while (isRecording && gen == sessionGen) {
            DWORD streamIdx = 0, flags = 0;
            LONGLONG timestamp = 0;
            ComPtr<IMFSample> sample;

            HRESULT hr;
            {
                std::lock_guard<std::mutex> lock(engineMutex);
                if (!audioReader) break;
                hr = audioReader->ReadSample(MF_SOURCE_READER_FIRST_AUDIO_STREAM, 0, &streamIdx, &flags, &timestamp, &sample);
            }

            if (FAILED(hr) || !sample) {
                std::this_thread::sleep_for(std::chrono::milliseconds(5));
                continue;
            }

            std::lock_guard<std::mutex> lock(engineMutex);
            if (sinkWriter && recBaseTime >= 0) {
                LONGLONG adjTime = timestamp - recBaseTime;
                if (adjTime < 0) adjTime = 0;
                sample->SetSampleTime(adjTime);
                sinkWriter->WriteSample(audioStreamIdx, sample.Get());
            }
        }
        CoUninitialize();
    }

    bool StartRecording(const std::wstring& folder, bool recordAudio, const std::wstring& micLink) {
        if (isRecording || !videoReader) return false;

        SYSTEMTIME st;
        GetLocalTime(&st);
        wchar_t fileName[MAX_PATH];
        swprintf_s(fileName, L"%s\\rec_%04d%02d%02d_%02d%02d%02d.mp4",
            folder.c_str(), st.wYear, st.wMonth, st.wDay, st.wHour, st.wMinute, st.wSecond);

        std::lock_guard<std::mutex> lock(engineMutex);

        ComPtr<IMFAttributes> sinkAttr;
        MFCreateAttributes(&sinkAttr, 3);
        sinkAttr->SetUnknown(MF_SINK_WRITER_D3D_MANAGER, dxgiManager.Get());
        sinkAttr->SetUINT32(MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS, TRUE);
        sinkAttr->SetUINT32(MF_SINK_WRITER_DISABLE_THROTTLING, TRUE);

        if (FAILED(MFCreateSinkWriterFromURL(fileName, nullptr, sinkAttr.Get(), &sinkWriter))) {
            PostStatus(L"Failed to create MP4 file", RGB(220, 38, 38));
            return false;
        }

        ComPtr<IMFMediaType> vidOut;
        MFCreateMediaType(&vidOut);
        vidOut->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Video);
        vidOut->SetGUID(MF_MT_SUBTYPE, MFVideoFormat_H264);
        vidOut->SetUINT32(MF_MT_AVG_BITRATE, 16000000);
        vidOut->SetUINT32(MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive);
        MFSetAttributeSize(vidOut.Get(), MF_MT_FRAME_SIZE, camWidth, camHeight);
        MFSetAttributeRatio(vidOut.Get(), MF_MT_FRAME_RATE, camFpsNum, camFpsDen);
        MFSetAttributeRatio(vidOut.Get(), MF_MT_PIXEL_ASPECT_RATIO, 1, 1);

        if (FAILED(sinkWriter->AddStream(vidOut.Get(), &videoStreamIdx))) {
            sinkWriter.Reset();
            return false;
        }

        ComPtr<IMFMediaType> vidIn;
        videoReader->GetCurrentMediaType(MF_SOURCE_READER_FIRST_VIDEO_STREAM, &vidIn);
        sinkWriter->SetInputMediaType(videoStreamIdx, vidIn.Get(), nullptr);

        bool hasAudio = false;
        if (recordAudio && !micLink.empty()) {
            ComPtr<IMFAttributes> audAttr;
            MFCreateAttributes(&audAttr, 2);
            audAttr->SetGUID(MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE, MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_AUDCAP_GUID);
            audAttr->SetString(MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_AUDCAP_SYMBOLIC_LINK, micLink.c_str());

            ComPtr<IMFMediaSource> audSrc;
            if (SUCCEEDED(MFCreateDeviceSource(audAttr.Get(), &audSrc)) &&
                SUCCEEDED(MFCreateSourceReaderFromMediaSource(audSrc.Get(), nullptr, &audioReader))) {

                ComPtr<IMFMediaType> pcmType;
                MFCreateMediaType(&pcmType);
                pcmType->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Audio);
                pcmType->SetGUID(MF_MT_SUBTYPE, MFAudioFormat_PCM);
                pcmType->SetUINT32(MF_MT_AUDIO_SAMPLES_PER_SECOND, 48000);
                pcmType->SetUINT32(MF_MT_AUDIO_NUM_CHANNELS, 2);
                pcmType->SetUINT32(MF_MT_AUDIO_BITS_PER_SAMPLE, 16);
                pcmType->SetUINT32(MF_MT_AUDIO_BLOCK_ALIGNMENT, 4);
                pcmType->SetUINT32(MF_MT_AUDIO_AVG_BYTES_PER_SECOND, 192000);
                audioReader->SetCurrentMediaType(MF_SOURCE_READER_FIRST_AUDIO_STREAM, nullptr, pcmType.Get());

                ComPtr<IMFMediaType> aacType;
                MFCreateMediaType(&aacType);
                aacType->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Audio);
                aacType->SetGUID(MF_MT_SUBTYPE, MFAudioFormat_AAC);
                aacType->SetUINT32(MF_MT_AUDIO_SAMPLES_PER_SECOND, 48000);
                aacType->SetUINT32(MF_MT_AUDIO_NUM_CHANNELS, 2);
                aacType->SetUINT32(MF_MT_AUDIO_BITS_PER_SAMPLE, 16);
                aacType->SetUINT32(MF_MT_AUDIO_AVG_BYTES_PER_SECOND, 24000);

                if (SUCCEEDED(sinkWriter->AddStream(aacType.Get(), &audioStreamIdx)) &&
                    SUCCEEDED(sinkWriter->SetInputMediaType(audioStreamIdx, pcmType.Get(), nullptr))) {
                    hasAudio = true;
                } else {
                    audioReader.Reset();
                }
            }
        }

        if (FAILED(sinkWriter->BeginWriting())) {
            sinkWriter.Reset();
            audioReader.Reset();
            return false;
        }

        recBaseTime = -1;
        isRecording = true;
        if (hasAudio) {
            audioThread = std::thread(&RecorderEngine::AudioLoop, this, sessionGen.load());
        }
        PostStatus(L"● Recording (GPU)...", RGB(220, 38, 38));
        return true;
    }

    void StopRecording() {
        if (!isRecording) return;
        isRecording = false;
        if (audioThread.joinable()) audioThread.join();

        {
            std::lock_guard<std::mutex> lock(engineMutex);
            if (sinkWriter) {
                sinkWriter->Finalize();
                sinkWriter.Reset();
            }
            audioReader.Reset();
        }
        PostStatus(L"Saved! Ready", RGB(22, 163, 74));
    }
};

RecorderEngine g_engine;
std::vector<DeviceItem> g_cams;
std::vector<DeviceItem> g_mics;
std::wstring g_saveFolder;
std::wstring g_statusText = L"Ready";
COLORREF g_statusColor = RGB(22, 163, 74);
HFONT g_font = nullptr;
HFONT g_boldFont = nullptr;
NOTIFYICONDATAW g_nid = {};

void UpdateTrayIcon(HWND hwnd, bool recording) {
    g_nid.hIcon = LoadIcon(nullptr, recording ? IDI_ERROR : IDI_APPLICATION);
    wcscpy_s(g_nid.szTip, recording ? L"GoPro Recorder - Recording..." : L"GoPro Recorder - Ready");
    Shell_NotifyIconW(NIM_MODIFY, &g_nid);
}

void ToggleRecFromUI(HWND hwnd);

void RefreshDeviceCombos(HWND hwnd) {
    HWND hCam = GetDlgItem(hwnd, IDC_CAM_COMBO);
    HWND hMic = GetDlgItem(hwnd, IDC_MIC_COMBO);

    wchar_t prevCam[256] = {};
    GetWindowTextW(hCam, prevCam, 256);

    SendMessageW(hCam, CB_RESETCONTENT, 0, 0);
    g_cams = RecorderEngine::EnumerateDevices(MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_VIDCAP_GUID);
    int selCam = 0;
    for (int i = 0; i < (int)g_cams.size(); i++) {
        SendMessageW(hCam, CB_ADDSTRING, 0, (LPARAM)g_cams[i].name.c_str());
        if (g_cams[i].name == prevCam || (prevCam[0] == 0 && g_cams[i].name.find(L"GoPro") != std::wstring::npos)) {
            selCam = i;
        }
    }
    if (!g_cams.empty()) SendMessageW(hCam, CB_SETCURSEL, selCam, 0);

    SendMessageW(hMic, CB_RESETCONTENT, 0, 0);
    g_mics = RecorderEngine::EnumerateDevices(MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_AUDCAP_GUID);
    for (const auto& m : g_mics) {
        SendMessageW(hMic, CB_ADDSTRING, 0, (LPARAM)m.name.c_str());
    }
    if (!g_mics.empty()) SendMessageW(hMic, CB_SETCURSEL, 0, 0);
}

void ConnectSelectedCamera(HWND hwnd) {
    int idx = (int)SendDlgItemMessageW(hwnd, IDC_CAM_COMBO, CB_GETCURSEL, 0, 0);
    int resIdx = (int)SendDlgItemMessageW(hwnd, IDC_RES_COMBO, CB_GETCURSEL, 0, 0);
    UINT32 w = 0, h = 0;
    if (resIdx == 1) { w = 1920; h = 1080; }
    else if (resIdx == 2) { w = 1280; h = 720; }
    else if (resIdx == 3) { w = 640; h = 480; }

    std::wstring link = (idx >= 0 && idx < (int)g_cams.size()) ? g_cams[idx].symLink : L"";
    std::thread([link, w, h]() {
        g_engine.OpenCamera(link, w, h);
    }).detach();
}

int GetSplitMinutes(HWND hwnd) {
    int idx = (int)SendDlgItemMessageW(hwnd, IDC_SPLIT_COMBO, CB_GETCURSEL, 0, 0);
    int mins[] = { 0, 1, 5, 9, 15, 30, 60 };
    return (idx >= 0 && idx < 7) ? mins[idx] : 0;
}

void ToggleRecFromUI(HWND hwnd) {
    if (g_engine.isRecording) {
        KillTimer(hwnd, ID_TIMER_SPLIT);
        g_engine.StopRecording();
        SetDlgItemTextW(hwnd, IDC_REC_BTN, L"● Start Recording (F12)");
        UpdateTrayIcon(hwnd, false);
    } else {
        bool recAudio = (SendDlgItemMessageW(hwnd, IDC_AUDIO_CHK, BM_GETCHECK, 0, 0) == BST_CHECKED);
        int micIdx = (int)SendDlgItemMessageW(hwnd, IDC_MIC_COMBO, CB_GETCURSEL, 0, 0);
        std::wstring micLink = (micIdx >= 0 && micIdx < (int)g_mics.size()) ? g_mics[micIdx].symLink : L"";

        if (g_engine.StartRecording(g_saveFolder, recAudio, micLink)) {
            SetDlgItemTextW(hwnd, IDC_REC_BTN, L"■ Stop Recording (F12)");
            UpdateTrayIcon(hwnd, true);
            int mins = GetSplitMinutes(hwnd);
            if (mins > 0) SetTimer(hwnd, ID_TIMER_SPLIT, mins * 60 * 1000, nullptr);
        }
    }
}

bool IsStartupEnabled() {
    HKEY hKey;
    if (RegOpenKeyExW(HKEY_CURRENT_USER, L"Software\\Microsoft\\Windows\\CurrentVersion\\Run", 0, KEY_READ, &hKey) == ERROR_SUCCESS) {
        DWORD type = 0, size = 0;
        bool exists = (RegQueryValueExW(hKey, L"GoProNativeRecorder", nullptr, &type, nullptr, &size) == ERROR_SUCCESS);
        RegCloseKey(hKey);
        return exists;
    }
    return false;
}

void SetStartupEnabled(bool enable) {
    HKEY hKey;
    if (RegOpenKeyExW(HKEY_CURRENT_USER, L"Software\\Microsoft\\Windows\\CurrentVersion\\Run", 0, KEY_ALL_ACCESS, &hKey) == ERROR_SUCCESS) {
        if (enable) {
            wchar_t exePath[MAX_PATH];
            GetModuleFileNameW(nullptr, exePath, MAX_PATH);
            std::wstring cmd = L"\"" + std::wstring(exePath) + L"\"";
            RegSetValueExW(hKey, L"GoProNativeRecorder", 0, REG_SZ, (const BYTE*)cmd.c_str(), (DWORD)((cmd.size() + 1) * sizeof(wchar_t)));
        } else {
            RegDeleteValueW(hKey, L"GoProNativeRecorder");
        }
        RegCloseKey(hKey);
    }
}

LRESULT CALLBACK WndProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    switch (msg) {
    case WM_CREATE: {
        g_font = CreateFontW(16, 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, L"Segoe UI");
        g_boldFont = CreateFontW(16, 0, 0, 0, FW_BOLD, FALSE, FALSE, FALSE, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, L"Segoe UI");

        auto MakeCtrl = [&](LPCWSTR cls, LPCWSTR text, DWORD style, int x, int y, int w, int h, int id, bool bold = false) {
            HWND c = CreateWindowW(cls, text, WS_CHILD | WS_VISIBLE | style, x, y, w, h, hwnd, (HMENU)(INT_PTR)id, nullptr, nullptr);
            SendMessageW(c, WM_SETFONT, (WPARAM)(bold ? g_boldFont : g_font), TRUE);
            return c;
        };

        MakeCtrl(L"STATIC", L"Camera:", 0, 14, 14, 60, 22, 0, true);
        MakeCtrl(L"COMBOBOX", L"", CBS_DROPDOWNLIST | WS_VSCROLL, 76, 10, 230, 200, IDC_CAM_COMBO);
        MakeCtrl(L"BUTTON", L"↻", BS_PUSHBUTTON, 312, 10, 30, 25, IDC_REFRESH_BTN);
        MakeCtrl(L"STATIC", L"Res:", 0, 352, 14, 34, 22, 0, true);
        HWND hRes = MakeCtrl(L"COMBOBOX", L"", CBS_DROPDOWNLIST, 388, 10, 125, 150, IDC_RES_COMBO);
        const wchar_t* resItems[] = { L"Auto (Native)", L"1920x1080", L"1280x720", L"640x480" };
        for (auto r : resItems) SendMessageW(hRes, CB_ADDSTRING, 0, (LPARAM)r);
        SendMessageW(hRes, CB_SETCURSEL, 0, 0);

        MakeCtrl(L"BUTTON", L"● Start Recording (F12)", BS_PUSHBUTTON, 525, 9, 175, 28, IDC_REC_BTN, true);
        MakeCtrl(L"STATIC", L"Ready", 0, 710, 14, 175, 22, IDC_STATUS_LBL, true);

        HWND hAud = MakeCtrl(L"BUTTON", L"Record Audio:", BS_AUTOCHECKBOX, 14, 46, 110, 22, IDC_AUDIO_CHK, true);
        SendMessageW(hAud, BM_SETCHECK, BST_CHECKED, 0);
        MakeCtrl(L"COMBOBOX", L"", CBS_DROPDOWNLIST | WS_VSCROLL, 128, 43, 240, 200, IDC_MIC_COMBO);

        MakeCtrl(L"STATIC", L"Auto-Split:", 0, 380, 46, 72, 22, 0, true);
        HWND hSplit = MakeCtrl(L"COMBOBOX", L"", CBS_DROPDOWNLIST, 455, 43, 130, 200, IDC_SPLIT_COMBO);
        const wchar_t* splitItems[] = { L"No Limit", L"1 Min", L"5 Mins", L"9 Mins (Default)", L"15 Mins", L"30 Mins", L"60 Mins" };
        for (auto s : splitItems) SendMessageW(hSplit, CB_ADDSTRING, 0, (LPARAM)s);
        SendMessageW(hSplit, CB_SETCURSEL, 3, 0);

        MakeCtrl(L"STATIC", L"After Limit:", 0, 598, 46, 75, 22, 0, true);
        HWND hAfter = MakeCtrl(L"COMBOBOX", L"", CBS_DROPDOWNLIST, 676, 43, 200, 200, IDC_AFTER_COMBO);
        const wchar_t* afterItems[] = { L"Start New Recording", L"Do Nothing", L"Exit App", L"Shutdown PC", L"Hibernate PC" };
        for (auto a : afterItems) SendMessageW(hAfter, CB_ADDSTRING, 0, (LPARAM)a);
        SendMessageW(hAfter, CB_SETCURSEL, 0, 0);

        MakeCtrl(L"BUTTON", L"Open Save Folder", BS_PUSHBUTTON, 14, 76, 125, 25, IDC_OPEN_DIR_BTN);
        MakeCtrl(L"BUTTON", L"Change Folder...", BS_PUSHBUTTON, 146, 76, 115, 25, IDC_CHG_DIR_BTN);
        std::wstring folderLabel = L"Folder: " + g_saveFolder;
        MakeCtrl(L"STATIC", folderLabel.c_str(), SS_PATHELLIPSIS, 270, 80, 450, 20, IDC_FOLDER_LBL);

        HWND hStart = MakeCtrl(L"BUTTON", L"Start with Windows", BS_AUTOCHECKBOX, 735, 78, 145, 22, IDC_STARTUP_CHK);
        if (IsStartupEnabled()) SendMessageW(hStart, BM_SETCHECK, BST_CHECKED, 0);

        HWND hPrev = CreateWindowW(L"STATIC", L"", WS_CHILD | WS_VISIBLE | SS_BLACKRECT, 23, 112, 854, 480, hwnd, (HMENU)IDC_PREVIEW_PANEL, nullptr, nullptr);

        g_engine.hwndMain = hwnd;
        g_engine.InitD3D11(hPrev);
        RefreshDeviceCombos(hwnd);
        ConnectSelectedCamera(hwnd);

        RegisterHotKey(hwnd, ID_HOTKEY_F12, 0, VK_F12);

        g_nid.cbSize = sizeof(g_nid);
        g_nid.hWnd = hwnd;
        g_nid.uID = 1;
        g_nid.uFlags = NIF_ICON | NIF_MESSAGE | NIF_TIP;
        g_nid.uCallbackMessage = WM_TRAYICON;
        g_nid.hIcon = LoadIcon(nullptr, IDI_APPLICATION);
        wcscpy_s(g_nid.szTip, L"GoPro Native GPU Recorder");
        Shell_NotifyIconW(NIM_ADD, &g_nid);
        break;
    }
    case WM_COMMAND: {
        int id = LOWORD(wParam);
        int code = HIWORD(wParam);
        if ((id == IDC_CAM_COMBO || id == IDC_RES_COMBO) && code == CBN_SELCHANGE) {
            if (!g_engine.isRecording) ConnectSelectedCamera(hwnd);
        } else if (id == IDC_REFRESH_BTN) {
            if (!g_engine.isRecording) {
                RefreshDeviceCombos(hwnd);
                ConnectSelectedCamera(hwnd);
            }
        } else if (id == IDC_REC_BTN || id == IDM_TRAY_REC) {
            ToggleRecFromUI(hwnd);
        } else if (id == IDC_OPEN_DIR_BTN) {
            ShellExecuteW(nullptr, L"open", g_saveFolder.c_str(), nullptr, nullptr, SW_SHOW);
        } else if (id == IDC_CHG_DIR_BTN) {
            BROWSEINFOW bi = {};
            bi.hwndOwner = hwnd;
            bi.lpszTitle = L"Select Save Folder";
            bi.ulFlags = BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE;
            LPITEMIDLIST pidl = SHBrowseForFolderW(&bi);
            if (pidl) {
                wchar_t path[MAX_PATH];
                if (SHGetPathFromIDListW(pidl, path)) {
                    g_saveFolder = path;
                    std::wstring lbl = L"Folder: " + g_saveFolder;
                    SetDlgItemTextW(hwnd, IDC_FOLDER_LBL, lbl.c_str());
                }
                CoTaskMemFree(pidl);
            }
        } else if (id == IDC_STARTUP_CHK) {
            bool chk = (SendDlgItemMessageW(hwnd, IDC_STARTUP_CHK, BM_GETCHECK, 0, 0) == BST_CHECKED);
            SetStartupEnabled(chk);
        } else if (id == IDM_TRAY_OPEN) {
            ShowWindow(hwnd, SW_RESTORE);
            SetForegroundWindow(hwnd);
        } else if (id == IDM_TRAY_EXIT) {
            DestroyWindow(hwnd);
        }
        break;
    }
    case WM_TIMER: {
        if (wParam == ID_TIMER_SPLIT && g_engine.isRecording) {
            KillTimer(hwnd, ID_TIMER_SPLIT);
            g_engine.StopRecording();
            SetDlgItemTextW(hwnd, IDC_REC_BTN, L"● Start Recording (F12)");
            UpdateTrayIcon(hwnd, false);

            int act = (int)SendDlgItemMessageW(hwnd, IDC_AFTER_COMBO, CB_GETCURSEL, 0, 0);
            if (act == 0) ToggleRecFromUI(hwnd);
            else if (act == 2) DestroyWindow(hwnd);
            else if (act == 3) system("shutdown /s /t 5");
            else if (act == 4) system("shutdown /h");
        }
        break;
    }
    case WM_HOTKEY: {
        if (wParam == ID_HOTKEY_F12) ToggleRecFromUI(hwnd);
        break;
    }
    case WM_STATUS_UPDATE: {
        auto* payload = reinterpret_cast<std::pair<std::wstring, COLORREF>*>(lParam);
        g_statusText = payload->first;
        g_statusColor = payload->second;
        delete payload;
        SetDlgItemTextW(hwnd, IDC_STATUS_LBL, g_statusText.c_str());
        InvalidateRect(GetDlgItem(hwnd, IDC_STATUS_LBL), nullptr, TRUE);
        break;
    }
    case WM_CTLCOLORSTATIC: {
        HDC hdc = (HDC)wParam;
        HWND hCtrl = (HWND)lParam;
        if (GetDlgCtrlID(hCtrl) == IDC_STATUS_LBL) {
            SetTextColor(hdc, g_statusColor);
            SetBkMode(hdc, TRANSPARENT);
            return (LRESULT)GetSysColorBrush(COLOR_WINDOW);
        }
        SetBkMode(hdc, TRANSPARENT);
        return (LRESULT)GetSysColorBrush(COLOR_WINDOW);
    }
    case WM_TRAYICON: {
        if (lParam == WM_LBUTTONDBLCLK) {
            ShowWindow(hwnd, SW_RESTORE);
            SetForegroundWindow(hwnd);
        } else if (lParam == WM_RBUTTONUP) {
            POINT pt;
            GetCursorPos(&pt);
            HMENU hMenu = CreatePopupMenu();
            AppendMenuW(hMenu, MF_STRING, IDM_TRAY_OPEN, L"Open Window");
            AppendMenuW(hMenu, MF_STRING, IDM_TRAY_REC, g_engine.isRecording ? L"Stop Recording (F12)" : L"Start Recording (F12)");
            AppendMenuW(hMenu, MF_SEPARATOR, 0, nullptr);
            AppendMenuW(hMenu, MF_STRING, IDM_TRAY_EXIT, L"Quit");
            SetForegroundWindow(hwnd);
            TrackPopupMenu(hMenu, TPM_BOTTOMALIGN | TPM_LEFTALIGN, pt.x, pt.y, 0, hwnd, nullptr);
            DestroyMenu(hMenu);
        }
        break;
    }
    case WM_CLOSE: {
        ShowWindow(hwnd, SW_HIDE);
        return 0;
    }
    case WM_DESTROY: {
        UnregisterHotKey(hwnd, ID_HOTKEY_F12);
        g_engine.StopRecording();
        g_engine.running = false;
        if (g_engine.captureThread.joinable()) g_engine.captureThread.join();
        Shell_NotifyIconW(NIM_DELETE, &g_nid);
        PostQuitMessage(0);
        break;
    }
    default:
        return DefWindowProcW(hwnd, msg, wParam, lParam);
    }
    return 0;
}

int WINAPI wWinMain(HINSTANCE hInst, HINSTANCE, PWSTR, int nCmdShow) {
    CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    MFStartup(MF_VERSION);

    PWSTR vidPath = nullptr;
    if (SUCCEEDED(SHGetKnownFolderPath(FOLDERID_Videos, 0, nullptr, &vidPath))) {
        g_saveFolder = std::wstring(vidPath) + L"\\WebcamRecordings";
        CoTaskMemFree(vidPath);
    } else {
        g_saveFolder = L"C:\\WebcamRecordings";
    }
    CreateDirectoryW(g_saveFolder.c_str(), nullptr);

    WNDCLASSEXW wc = {};
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = WndProc;
    wc.hInstance = hInst;
    wc.hCursor = LoadCursor(nullptr, IDC_ARROW);
    wc.hbrBackground = (HBRUSH)(COLOR_WINDOW + 1);
    wc.lpszClassName = L"GoProNativeRecorderWnd";
    RegisterClassExW(&wc);

    RECT rc = { 0, 0, 900, 615 };
    AdjustWindowRect(&rc, WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX, FALSE);

    HWND hwnd = CreateWindowExW(
        0, wc.lpszClassName, L"GoPro & Canon Native GPU Recorder (C++ / DirectX 11)",
        WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX,
        CW_USEDEFAULT, CW_USEDEFAULT, rc.right - rc.left, rc.bottom - rc.top,
        nullptr, nullptr, hInst, nullptr
    );

    ShowWindow(hwnd, nCmdShow);
    UpdateWindow(hwnd);

    MSG msg;
    while (GetMessageW(&msg, nullptr, 0, 0)) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }

    MFShutdown();
    CoUninitialize();
    return 0;
}
