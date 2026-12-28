// 插件登记处：每个插件脚本在这里登记一个工厂函数，外壳启动时逐个实例化。
// 某个脚本加载时出错，只记在它自己名下，别的插件照常登记。
'use strict';

window.Console = (function () {
  const factories = {};
  const errors = {};
  window.addEventListener('error', function (event) {
    // 语法错误带 filename，脚本文件取不到时只有出事的那个标签。
    const source = event.filename || (event.target && event.target.src) || '';
    const match = /\/plugins\/([a-z0-9][a-z0-9.-]*)\//.exec(source);
    if (match && !errors[match[1]]) errors[match[1]] = event.message || '脚本没加载成功';
  }, true);
  return {
    factories: factories,
    errors: errors,
    register: function (id, factory) {
      // 插件脚本只能登记自己的标识，写错了也顶不掉别的插件。
      const script = document.currentScript && document.currentScript.src;
      if (script && script.indexOf('/plugins/' + id + '/') < 0) return;
      factories[id] = factory;
    }
  };
})();
