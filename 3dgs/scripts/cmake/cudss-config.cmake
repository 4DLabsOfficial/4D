get_filename_component(_CUDSS_PREFIX "${CMAKE_CURRENT_LIST_DIR}/../../.." ABSOLUTE)

if(NOT TARGET cudss)
  add_library(cudss SHARED IMPORTED)
  set_target_properties(cudss PROPERTIES
    IMPORTED_LOCATION "${_CUDSS_PREFIX}/lib/libcudss.so"
    INTERFACE_INCLUDE_DIRECTORIES "${_CUDSS_PREFIX}/include"
  )
endif()

set(cudss_FOUND TRUE)
set(cudss_VERSION "0.7.1.4")
