cmake_minimum_required(VERSION 3.20)
project(GoProRecorder LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

add_executable(GoProRecorder WIN32 main.cpp)

target_compile_definitions(GoProRecorder PRIVATE UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX)
target_link_libraries(GoProRecorder PRIVATE
    mf mfplat mfreadwrite mfuuid
    d3d11 dxgi
    comctl32 shell32 ole32 user32 gdi32 advapi32
)

if(MSVC)
    target_compile_options(GoProRecorder PRIVATE /W3 /O2 /EHsc)
    target_link_options(GoProRecorder PRIVATE /SUBSYSTEM:WINDOWS)
endif()
