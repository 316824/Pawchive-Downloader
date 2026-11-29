"""Build-time PyJNIus JNI lookup adapter for Qt's native worker threads.

JNI FindClass on an attached native thread sees the bootstrap loader. Use a
Java thread's public context ClassLoader when that lookup fails. All objects
stay raw JNI references; converting Object to a Python JavaClass first would
try FindClass again for QtActivity/QtThread and recreate the same failure.
"""
from pathlib import Path
import re


HELPER = r'''
# Pawchive Qt class-loader adapter; keep original JNI FindClass calls here.
from libc.string cimport strlen
cdef jobject _pawchive_app_loader = NULL

cdef bint _pawchive_clear_exception(JNIEnv *env) noexcept:
    cdef jthrowable error = env[0].ExceptionOccurred(env)
    if error != NULL:
        env[0].ExceptionClear(env)
        env[0].DeleteLocalRef(env, error)
        return True
    return False

cdef jclass _pawchive_load_with(JNIEnv *env, jobject loader,
                               jmethodID load_method, jstring name) noexcept:
    global _pawchive_app_loader
    cdef jclass found = NULL
    cdef jobject cached = NULL
    if loader == NULL or load_method == NULL:
        return NULL
    found = <jclass>env[0].CallObjectMethod(env, loader, load_method, name)
    if _pawchive_clear_exception(env):
        if found != NULL:
            env[0].DeleteLocalRef(env, found)
        return NULL
    if found != NULL and not env[0].IsSameObject(env, loader, _pawchive_app_loader):
        cached = env[0].NewGlobalRef(env, loader)
        if cached != NULL:
            if _pawchive_app_loader != NULL:
                env[0].DeleteGlobalRef(env, _pawchive_app_loader)
            _pawchive_app_loader = cached
        else:
            _pawchive_clear_exception(env)
    return found

cdef jclass _pawchive_find_class_gil(JNIEnv *env, const char *name) noexcept:
    cdef jclass found = env[0].FindClass(env, <char *>name)
    cdef jthrowable original = NULL
    cdef jclass loader_class = NULL
    cdef jclass thread_class = NULL
    cdef jclass map_class = NULL
    cdef jclass set_class = NULL
    cdef jclass iterator_class = NULL
    cdef jobject thread = NULL
    cdef jobject loader = NULL
    cdef jobject threads = NULL
    cdef jobject keys = NULL
    cdef jobject iterator = NULL
    cdef jmethodID load_method = NULL
    cdef jmethodID context_method = NULL
    cdef jmethodID method = NULL
    cdef jmethodID has_next = NULL
    cdef jmethodID next_thread = NULL
    cdef jstring dotted_name = NULL
    cdef char *dotted = NULL
    cdef size_t length = 0
    cdef size_t offset = 0
    cdef int index = 0
    if found != NULL:
        return found
    original = env[0].ExceptionOccurred(env)
    env[0].ExceptionClear(env)
    try:
        loader_class = env[0].FindClass(env, <char *>"java/lang/ClassLoader")
        if _pawchive_clear_exception(env) or loader_class == NULL:
            return NULL
        load_method = env[0].GetMethodID(env, loader_class, "loadClass",
                                       "(Ljava/lang/String;)Ljava/lang/Class;")
        if _pawchive_clear_exception(env) or load_method == NULL:
            return NULL
        length = strlen(name)
        dotted = <char *>malloc(length + 1)
        if dotted == NULL:
            return NULL
        for offset in range(length):
            dotted[offset] = 46 if name[offset] == 47 else name[offset]
        dotted[length] = 0
        dotted_name = env[0].NewStringUTF(env, dotted)
        if _pawchive_clear_exception(env) or dotted_name == NULL:
            return NULL
        found = _pawchive_load_with(env, _pawchive_app_loader, load_method, dotted_name)
        if found != NULL:
            return found
        thread_class = env[0].FindClass(env, <char *>"java/lang/Thread")
        if _pawchive_clear_exception(env) or thread_class == NULL:
            return NULL
        context_method = env[0].GetMethodID(env, thread_class, "getContextClassLoader",
                                           "()Ljava/lang/ClassLoader;")
        method = env[0].GetStaticMethodID(env, thread_class, "currentThread", "()Ljava/lang/Thread;")
        if _pawchive_clear_exception(env) or context_method == NULL or method == NULL:
            return NULL
        thread = env[0].CallStaticObjectMethod(env, thread_class, method)
        if not _pawchive_clear_exception(env) and thread != NULL:
            loader = env[0].CallObjectMethod(env, thread, context_method)
            if not _pawchive_clear_exception(env):
                found = _pawchive_load_with(env, loader, load_method, dotted_name)
            if loader != NULL:
                env[0].DeleteLocalRef(env, loader)
                loader = NULL
            env[0].DeleteLocalRef(env, thread)
            thread = NULL
            if found != NULL:
                return found
        method = env[0].GetStaticMethodID(env, thread_class, "getAllStackTraces", "()Ljava/util/Map;")
        if _pawchive_clear_exception(env) or method == NULL:
            return NULL
        threads = env[0].CallStaticObjectMethod(env, thread_class, method)
        if _pawchive_clear_exception(env) or threads == NULL:
            return NULL
        map_class = env[0].FindClass(env, <char *>"java/util/Map")
        if _pawchive_clear_exception(env) or map_class == NULL:
            return NULL
        method = env[0].GetMethodID(env, map_class, "keySet", "()Ljava/util/Set;")
        if _pawchive_clear_exception(env) or method == NULL:
            return NULL
        keys = env[0].CallObjectMethod(env, threads, method)
        if _pawchive_clear_exception(env) or keys == NULL:
            return NULL
        set_class = env[0].FindClass(env, <char *>"java/util/Set")
        if _pawchive_clear_exception(env) or set_class == NULL:
            return NULL
        method = env[0].GetMethodID(env, set_class, "iterator", "()Ljava/util/Iterator;")
        if _pawchive_clear_exception(env) or method == NULL:
            return NULL
        iterator = env[0].CallObjectMethod(env, keys, method)
        if _pawchive_clear_exception(env) or iterator == NULL:
            return NULL
        iterator_class = env[0].FindClass(env, <char *>"java/util/Iterator")
        if _pawchive_clear_exception(env) or iterator_class == NULL:
            return NULL
        has_next = env[0].GetMethodID(env, iterator_class, "hasNext", "()Z")
        next_thread = env[0].GetMethodID(env, iterator_class, "next", "()Ljava/lang/Object;")
        if _pawchive_clear_exception(env) or has_next == NULL or next_thread == NULL:
            return NULL
        for index in range(256):
            if not env[0].CallBooleanMethod(env, iterator, has_next):
                _pawchive_clear_exception(env)
                break
            if _pawchive_clear_exception(env):
                break
            thread = env[0].CallObjectMethod(env, iterator, next_thread)
            if _pawchive_clear_exception(env):
                break
            if thread == NULL:
                continue
            loader = env[0].CallObjectMethod(env, thread, context_method)
            if not _pawchive_clear_exception(env):
                found = _pawchive_load_with(env, loader, load_method, dotted_name)
            if loader != NULL:
                env[0].DeleteLocalRef(env, loader)
                loader = NULL
            env[0].DeleteLocalRef(env, thread)
            thread = NULL
            if found != NULL:
                return found
        return NULL
    finally:
        if dotted != NULL:
            free(dotted)
        if dotted_name != NULL:
            env[0].DeleteLocalRef(env, dotted_name)
        if thread != NULL:
            env[0].DeleteLocalRef(env, thread)
        if loader != NULL:
            env[0].DeleteLocalRef(env, loader)
        if iterator != NULL:
            env[0].DeleteLocalRef(env, iterator)
        if keys != NULL:
            env[0].DeleteLocalRef(env, keys)
        if threads != NULL:
            env[0].DeleteLocalRef(env, threads)
        if iterator_class != NULL:
            env[0].DeleteLocalRef(env, iterator_class)
        if set_class != NULL:
            env[0].DeleteLocalRef(env, set_class)
        if map_class != NULL:
            env[0].DeleteLocalRef(env, map_class)
        if thread_class != NULL:
            env[0].DeleteLocalRef(env, thread_class)
        if loader_class != NULL:
            env[0].DeleteLocalRef(env, loader_class)
        if found == NULL:
            _pawchive_clear_exception(env)
            if original != NULL:
                env[0].Throw(env, original)
        if original != NULL:
            env[0].DeleteLocalRef(env, original)

cdef jclass pawchive_find_class(JNIEnv *env, const char *name) noexcept nogil:
    # Existing PyJNIus callers can release the GIL. Serialize the one cached
    # global reference; JNI calls themselves keep the thread's own JNIEnv.
    with gil:
        return _pawchive_find_class_gil(env, name)
'''


CALL=re.compile(r'\b([A-Za-z_]\w*)\[0\]\.FindClass\(\s*\1\s*,\s*')


def patch_sources(source_root):
    source_root=Path(source_root)
    directory=source_root/'jnius'
    main=directory/'jnius.pyx'
    if not main.is_file():raise RuntimeError('Expected the pinned PyJNIus source tree')
    text=main.read_text(encoding='utf-8')
    marker='include "pawchive_qt_classloader.pxi"'
    include='include "jnius_env.pxi"'
    if marker not in text:
        if text.count(include)!=1:raise RuntimeError('Unexpected PyJNIus includes; review the pinned source')
        text=text.replace(include,include+'\n'+marker)
        main.write_text(text,encoding='utf-8')
    changed=0
    for path in sorted(directory.iterdir()):
        if path.suffix not in ('.pyx','.pxi') or path.name=='pawchive_qt_classloader.pxi':continue
        text=path.read_text(encoding='utf-8')
        updated,count=CALL.subn(lambda match:'pawchive_find_class('+match.group(1)+', ',text)
        if count:path.write_text(updated,encoding='utf-8');changed+=count
    (directory/'pawchive_qt_classloader.pxi').write_text(HELPER,encoding='utf-8')
    # A second invocation is intentionally harmless for recipe rebuilds.
    if not any('pawchive_find_class(' in path.read_text(encoding='utf-8')
               for path in directory.glob('jnius_export_*.pxi')):
        raise RuntimeError('No PyJNIus class lookup sites were adapted')
    return changed
