cmake_minimum_required(VERSION 3.16)
project(page_search_cmmh_pipeline LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()

find_package(OpenMP REQUIRED)

find_path(BOOST_INCLUDE_DIR
  NAMES boost/program_options.hpp
  PATHS /usr/include)
find_library(BOOST_PROGRAM_OPTIONS_LIB
  NAMES boost_program_options
  PATHS /usr/lib/x86_64-linux-gnu /usr/lib)
find_path(MKL_INCLUDE_DIR
  NAMES mkl.h
  PATHS /usr/include/mkl /opt/intel/oneapi/mkl/latest/include)
find_library(MKL_INTEL_ILP64_LIB NAMES mkl_intel_ilp64)
find_library(MKL_INTEL_THREAD_LIB NAMES mkl_intel_thread)
find_library(MKL_CORE_LIB NAMES mkl_core)
find_library(IOMP5_LIB NAMES iomp5 PATHS /usr/lib/x86_64-linux-gnu /usr/lib/llvm-14/lib)
find_library(AIO_LIB NAMES aio)
find_library(NUMA_LIB NAMES numa)
find_library(TCMALLOC_LIB NAMES tcmalloc tcmalloc_minimal libtcmalloc.so.4 libtcmalloc_minimal.so.4)

foreach(required_var
    BOOST_INCLUDE_DIR
    BOOST_PROGRAM_OPTIONS_LIB
    MKL_INCLUDE_DIR
    MKL_INTEL_ILP64_LIB
    MKL_INTEL_THREAD_LIB
    MKL_CORE_LIB
    IOMP5_LIB
    AIO_LIB
    NUMA_LIB
    TCMALLOC_LIB)
  if(NOT ${required_var})
    message(FATAL_ERROR "Missing dependency: ${required_var}")
  endif()
endforeach()

set(PAGE_SEARCH_CORE_SOURCES
  src/ann_exception.cpp
  src/aux_utils.cpp
  src/distance.cpp
  src/index.cpp
  src/linux_aligned_file_reader.cpp
  src/cmmh_aligned_file_reader.cpp
  src/page_access.cpp
  src/cmmh_index_backing.cpp
  src/logger.cpp
  src/math_utils.cpp
  src/memory_mapper.cpp
  src/natural_number_map.cpp
  src/natural_number_set.cpp
  src/page_search.cpp
  src/partition_and_pq.cpp
  src/pq_flash_index.cpp
  src/utils.cpp)

add_library(starling_page_search_core STATIC ${PAGE_SEARCH_CORE_SOURCES})
target_include_directories(starling_page_search_core
  PUBLIC
    ${PROJECT_SOURCE_DIR}/include
    ${MKL_INCLUDE_DIR}
    ${BOOST_INCLUDE_DIR})
target_compile_definitions(starling_page_search_core PUBLIC USE_AVX2 MKL_ILP64)

if(NOT MSVC)
  target_compile_options(starling_page_search_core PRIVATE
    -march=native
    -Wall
    -fno-builtin-malloc
    -fno-builtin-calloc
    -fno-builtin-realloc
    -fno-builtin-free
    -fopenmp-simd
    -funroll-loops)
  target_compile_options(starling_page_search_core PRIVATE
    $<$<CONFIG:Debug>:-g -DDEBUG -Wextra>
    $<$<CONFIG:Release>:-Ofast -DNDEBUG -mtune=native -ftree-vectorize>)
endif()

target_link_libraries(starling_page_search_core
  PUBLIC
    OpenMP::OpenMP_CXX
    ${MKL_INTEL_ILP64_LIB}
    ${MKL_INTEL_THREAD_LIB}
    ${MKL_CORE_LIB}
    ${IOMP5_LIB}
    ${AIO_LIB}
    ${NUMA_LIB}
    ${TCMALLOC_LIB}
    pthread
    m
    dl)

execute_process(COMMAND git describe --always --dirty WORKING_DIRECTORY ${PROJECT_SOURCE_DIR}
  OUTPUT_VARIABLE PAGE_SEARCH_REVISION OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
add_executable(page_search apps/page_search.cpp)
target_compile_definitions(page_search PRIVATE PAGE_SEARCH_SOURCE_REVISION="${PAGE_SEARCH_REVISION}")
target_include_directories(page_search PRIVATE ${PROJECT_SOURCE_DIR}/include)
if(NOT MSVC)
  target_compile_options(page_search PRIVATE
    -march=native
    -Wall
    -fopenmp-simd
    -funroll-loops
    $<$<CONFIG:Debug>:-g -DDEBUG -Wextra>
    $<$<CONFIG:Release>:-Ofast -DNDEBUG -mtune=native -ftree-vectorize>)
endif()
target_link_libraries(page_search
  PRIVATE
    starling_page_search_core
    ${BOOST_PROGRAM_OPTIONS_LIB})

# The original executable is retained as an independent CLI reference.
add_executable(page_search_ssd_reference apps/ssd_reference.cpp tests/reference_page_search.cpp tests/reference_pq_flash_index.cpp)
target_compile_options(page_search_ssd_reference PRIVATE -march=native $<$<CONFIG:Release>:-Ofast>)
target_link_libraries(page_search_ssd_reference PRIVATE starling_page_search_core ${BOOST_PROGRAM_OPTIONS_LIB})
include(CTest)
if(BUILD_TESTING)
  add_executable(read_microbench tests/read_microbench.cpp)
  target_link_libraries(read_microbench PRIVATE starling_page_search_core)
  target_compile_options(read_microbench PRIVATE -march=native)
  add_executable(ssd_cache_test tests/ssd_cache_test.cpp)
  target_link_libraries(ssd_cache_test PRIVATE starling_page_search_core)
  target_compile_options(ssd_cache_test PRIVATE -march=native)
  add_test(NAME ssd_fifo_cache_contract COMMAND ssd_cache_test)
  add_executable(cmmh_reader_test tests/reader_test.cpp src/cmmh_aligned_file_reader.cpp src/cmmh_index_backing.cpp)
  target_include_directories(cmmh_reader_test PRIVATE include ${MKL_INCLUDE_DIR} ${BOOST_INCLUDE_DIR})
  target_compile_definitions(cmmh_reader_test PRIVATE USE_AVX2 MKL_ILP64)
  target_compile_options(cmmh_reader_test PRIVATE -march=native)
  target_link_libraries(cmmh_reader_test PRIVATE OpenMP::OpenMP_CXX ${NUMA_LIB} pthread)
  option(CMMH_READER_SANITIZERS "Instrument the reader contract test with ASan/UBSan" OFF)
  if(CMMH_READER_SANITIZERS)
    target_compile_options(cmmh_reader_test PRIVATE -fsanitize=address,undefined -fno-omit-frame-pointer)
    target_link_options(cmmh_reader_test PRIVATE -fsanitize=address,undefined)
  endif()
  add_test(NAME cmmh_reader_contract COMMAND cmmh_reader_test)
  set_tests_properties(cmmh_reader_contract PROPERTIES TIMEOUT 20 ENVIRONMENT "OMP_DYNAMIC=FALSE")
  add_executable(ssd_original_equivalence tests/search_equivalence.cpp tests/reference_page_search.cpp tests/reference_pq_flash_index.cpp)
  target_compile_definitions(ssd_original_equivalence PRIVATE ORIGINAL_REFERENCE)
  target_compile_options(ssd_original_equivalence PRIVATE -march=native $<$<CONFIG:Release>:-Ofast>)
  target_link_libraries(ssd_original_equivalence PRIVATE starling_page_search_core)
  add_executable(cmmh_search_equivalence tests/search_equivalence.cpp)
  target_link_libraries(cmmh_search_equivalence PRIVATE starling_page_search_core)
  target_compile_options(cmmh_search_equivalence PRIVATE -march=native)
  find_package(Python3 REQUIRED COMPONENTS Interpreter)
  add_test(NAME application_trace_analysis COMMAND ${Python3_EXECUTABLE} ${PROJECT_SOURCE_DIR}/tests/trace_analysis_test.py)
  add_custom_command(OUTPUT ${CMAKE_BINARY_DIR}/observed_page_search.cpp
    COMMAND ${Python3_EXECUTABLE} ${PROJECT_SOURCE_DIR}/tests/make_pipeline_probe.py
            ${PROJECT_SOURCE_DIR}/src/page_search.cpp ${CMAKE_BINARY_DIR}/observed_page_search.cpp
    DEPENDS src/page_search.cpp tests/make_pipeline_probe.py)
  add_executable(cmmh_pipeline_overlap tests/pipeline_overlap.cpp ${CMAKE_BINARY_DIR}/observed_page_search.cpp)
  target_link_libraries(cmmh_pipeline_overlap PRIVATE starling_page_search_core)
  target_compile_options(cmmh_pipeline_overlap PRIVATE -march=native)
  add_test(NAME starling_cmmh_equivalence
    COMMAND ${Python3_EXECUTABLE} ${PROJECT_SOURCE_DIR}/tests/run_equivalence.py
            --build ${CMAKE_BINARY_DIR} --output ${CMAKE_BINARY_DIR}/equivalence-results)
  set_tests_properties(starling_cmmh_equivalence PROPERTIES TIMEOUT 180)
endif()

if(BUILD_TESTING)
  add_executable(page_access_test tests/page_access_test.cpp src/page_access.cpp src/cmmh_index_backing.cpp)
  target_include_directories(page_access_test PRIVATE include ${MKL_INCLUDE_DIR} ${BOOST_INCLUDE_DIR})
  target_compile_definitions(page_access_test PRIVATE USE_AVX2 MKL_ILP64)
  target_compile_options(page_access_test PRIVATE -march=native)
  target_link_libraries(page_access_test PRIVATE OpenMP::OpenMP_CXX ${NUMA_LIB} pthread)
  if(CMMH_READER_SANITIZERS)
    target_compile_options(page_access_test PRIVATE -fsanitize=address,undefined -fno-omit-frame-pointer)
    target_link_options(page_access_test PRIVATE -fsanitize=address,undefined)
  endif()
  add_test(NAME iv_a_mailbox COMMAND page_access_test)
  set_tests_properties(iv_a_mailbox PROPERTIES TIMEOUT 30 ENVIRONMENT "OMP_DYNAMIC=FALSE")
  add_custom_command(OUTPUT ${CMAKE_BINARY_DIR}/observed_reference.cpp
    COMMAND ${Python3_EXECUTABLE} ${PROJECT_SOURCE_DIR}/tests/make_reference_observer.py
            ${PROJECT_SOURCE_DIR}/tests/reference_page_search.cpp ${CMAKE_BINARY_DIR}/observed_reference.cpp
    DEPENDS tests/reference_page_search.cpp tests/make_reference_observer.py)
  add_executable(iv_a_reference tests/iv_a_equivalence.cpp ${CMAKE_BINARY_DIR}/observed_reference.cpp tests/reference_pq_flash_index.cpp)
  target_compile_definitions(iv_a_reference PRIVATE ORIGINAL_REFERENCE)
  target_compile_options(iv_a_reference PRIVATE -march=native $<$<CONFIG:Release>:-Ofast>)
  target_link_libraries(iv_a_reference PRIVATE starling_page_search_core)
  add_executable(iv_a_equivalence tests/iv_a_equivalence.cpp)
  target_compile_options(iv_a_equivalence PRIVATE -march=native)
  target_link_libraries(iv_a_equivalence PRIVATE starling_page_search_core)
  add_executable(iv_a_pipeline_overlap tests/pipeline_overlap.cpp ${CMAKE_BINARY_DIR}/observed_page_search.cpp)
  target_compile_definitions(iv_a_pipeline_overlap PRIVATE IV_A_PROBE)
  target_compile_options(iv_a_pipeline_overlap PRIVATE -march=native $<$<CONFIG:Release>:-Ofast>)
  target_link_libraries(iv_a_pipeline_overlap PRIVATE starling_page_search_core)
  add_test(NAME iv_a_correctness COMMAND ${Python3_EXECUTABLE} ${PROJECT_SOURCE_DIR}/tests/run_iv_a_tests.py
    --build ${CMAKE_BINARY_DIR} --output ${CMAKE_BINARY_DIR}/iv-a-validation)
  set_tests_properties(iv_a_correctness PROPERTIES TIMEOUT 600 ENVIRONMENT "OMP_DYNAMIC=FALSE;OMP_NUM_THREADS=1;MKL_NUM_THREADS=1")
endif()

add_executable(page_prepare_microbench apps/page_prepare_microbench.cpp)
target_compile_options(page_prepare_microbench PRIVATE -march=native)
target_link_libraries(page_prepare_microbench PRIVATE starling_page_search_core)
add_executable(page_parallel_probe apps/page_parallel_probe.cpp)
target_compile_options(page_parallel_probe PRIVATE -march=native)
target_link_libraries(page_parallel_probe PRIVATE starling_page_search_core)

if(BUILD_TESTING)
  add_test(NAME iv_a_analysis_controller COMMAND ${Python3_EXECUTABLE} ${PROJECT_SOURCE_DIR}/tests/iv_a_tools_test.py)
  add_test(NAME iv_a_native_controller COMMAND ${Python3_EXECUTABLE} ${PROJECT_SOURCE_DIR}/tests/native_iv_a_test.py)
  add_test(NAME iv_a_parallel_probe COMMAND ${Python3_EXECUTABLE} ${PROJECT_SOURCE_DIR}/tests/native_probe_test.py $<TARGET_FILE:page_parallel_probe>)
  set_tests_properties(iv_a_parallel_probe PROPERTIES TIMEOUT 30)
  add_test(NAME nand_counter_control COMMAND ${Python3_EXECUTABLE} ${PROJECT_SOURCE_DIR}/tests/test_nand_counters.py)
  add_executable(aio_completion_test tests/aio_completion_test.cpp)
  target_link_libraries(aio_completion_test PRIVATE starling_page_search_core)
  target_compile_options(aio_completion_test PRIVATE -march=native)
  add_test(NAME aio_completion_validation COMMAND aio_completion_test)
  add_test(NAME iv_a_retained_backing COMMAND ${Python3_EXECUTABLE} ${PROJECT_SOURCE_DIR}/tests/iv_a_session_test.py
    ${CMAKE_BINARY_DIR} ${CMAKE_BINARY_DIR}/iv-a-session-validation)
  set_tests_properties(iv_a_retained_backing PROPERTIES TIMEOUT 300)
  add_test(NAME iv_h_timing_equivalence COMMAND ${Python3_EXECUTABLE} ${PROJECT_SOURCE_DIR}/tests/iv_h_timing_test.py
    $<TARGET_FILE:page_search> ${CMAKE_BINARY_DIR}/iv-h-validation)
  set_tests_properties(iv_h_timing_equivalence PROPERTIES TIMEOUT 120)
endif()

# Selective Page Search: dependency-free policy and full host-RAM fixtures.
if(BUILD_TESTING)
  add_executable(selective_policy_unit tests/selective_policy_unit.cpp)
  target_include_directories(selective_policy_unit PRIVATE ${PROJECT_SOURCE_DIR}/include)
  target_compile_options(selective_policy_unit PRIVATE -UNDEBUG)
  add_test(NAME selective_policy_unit COMMAND selective_policy_unit)
  add_executable(deferred_policy_unit tests/deferred_policy_unit.cpp)
  target_include_directories(deferred_policy_unit PRIVATE ${PROJECT_SOURCE_DIR}/include)
  target_compile_options(deferred_policy_unit PRIVATE -UNDEBUG)
  add_test(NAME deferred_policy_unit COMMAND deferred_policy_unit)
  add_test(NAME selective_search_correctness COMMAND ${Python3_EXECUTABLE} ${PROJECT_SOURCE_DIR}/tests/run_selective_tests.py
           --build ${CMAKE_BINARY_DIR} --output ${CMAKE_BINARY_DIR}/selective-validation)
  set_tests_properties(selective_search_correctness PROPERTIES TIMEOUT 600 ENVIRONMENT "OMP_DYNAMIC=FALSE;OMP_NUM_THREADS=1;MKL_NUM_THREADS=1")
  add_test(NAME selective_analysis_unit COMMAND ${Python3_EXECUTABLE} ${PROJECT_SOURCE_DIR}/tests/test_selective_analysis.py)
endif()
