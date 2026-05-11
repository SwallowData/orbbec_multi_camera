cmake_minimum_required(VERSION 3.16)
project(orbbec_multi_recorder LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

set(DEFAULT_ORBBEC_SDK_ROOT
    "${CMAKE_CURRENT_LIST_DIR}/../third_party/orbbec_sdk_cpp/OrbbecSDK_C_C++_v1.5.7_win_x64_release/SDK")
set(ORBBEC_SDK_ROOT "${DEFAULT_ORBBEC_SDK_ROOT}" CACHE PATH "Path to Orbbec SDK root containing include/ and lib/")

if(NOT EXISTS "${ORBBEC_SDK_ROOT}/include/libobsensor/ObSensor.hpp")
    message(FATAL_ERROR "Orbbec SDK headers not found. Set -DORBBEC_SDK_ROOT=.../SDK")
endif()

find_library(ORBBEC_SDK_LIB OrbbecSDK PATHS "${ORBBEC_SDK_ROOT}/lib" REQUIRED)
find_package(OpenCV REQUIRED)

add_executable(orbbec_multi_recorder src/main.cpp)
target_include_directories(orbbec_multi_recorder PRIVATE "${ORBBEC_SDK_ROOT}/include" ${OpenCV_INCLUDE_DIRS})
target_link_libraries(orbbec_multi_recorder PRIVATE "${ORBBEC_SDK_LIB}" ${OpenCV_LIBS})

if(MSVC)
    target_compile_options(orbbec_multi_recorder PRIVATE /W4 /permissive-)
else()
    target_compile_options(orbbec_multi_recorder PRIVATE -Wall -Wextra -Wpedantic)
endif()

add_custom_command(TARGET orbbec_multi_recorder POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E copy_if_different
            "${ORBBEC_SDK_ROOT}/lib/OrbbecSDK.dll"
            "$<TARGET_FILE_DIR:orbbec_multi_recorder>")

set(ORBBEC_EXAMPLE_BIN "${CMAKE_CURRENT_LIST_DIR}/../third_party/orbbec_sdk_cpp/OrbbecSDK_C_C++_v1.5.7_win_x64_release/Example/bin")
if(EXISTS "${ORBBEC_EXAMPLE_BIN}/opencv_world430.dll")
    add_custom_command(TARGET orbbec_multi_recorder POST_BUILD
        COMMAND ${CMAKE_COMMAND} -E copy_if_different
                "${ORBBEC_EXAMPLE_BIN}/opencv_world430.dll"
                "$<TARGET_FILE_DIR:orbbec_multi_recorder>")
endif()
