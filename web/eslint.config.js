import js from '@eslint/js';
import reactHooks from 'eslint-plugin-react-hooks';
import reactRefresh from 'eslint-plugin-react-refresh';
import globals from 'globals';
import tseslint from 'typescript-eslint';

export default tseslint.config(
  { ignores: ['dist', 'node_modules', 'playwright-report', 'coverage', 'src/api/**'] },
  js.configs.recommended,
  // Правила с проверкой типов включаются только для TypeScript: файлы вроде
  // самого eslint.config.js в программу tsconfig не входят, и парсер не смог бы
  // выдать для них информацию о типах.
  ...tseslint.configs.strictTypeChecked.map((config) => ({
    ...config,
    files: ['**/*.{ts,tsx}'],
  })),
  ...tseslint.configs.stylisticTypeChecked.map((config) => ({
    ...config,
    files: ['**/*.{ts,tsx}'],
  })),
  {
    files: ['**/*.{ts,tsx}'],
    languageOptions: {
      ecmaVersion: 2023,
      globals: globals.browser,
      parserOptions: {
        projectService: true,
        tsconfigRootDir: import.meta.dirname,
      },
    },
    plugins: {
      'react-hooks': reactHooks,
      'react-refresh': reactRefresh,
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      'react-refresh/only-export-components': ['warn', { allowConstantExport: true }],

      // FE-02: сохранённый XSS через тему заявки и имя пользователя. JSX
      // экранирует сам, и единственный способ это обойти — перечисленные ниже
      // лазейки. Форматированный текст пропускается через DOMPurify
      // (src/lib/sanitize.ts), другого пути в разметку у него нет.
      'react-hooks/react-compiler': 'off',
      'no-restricted-syntax': [
        'error',
        {
          selector: 'JSXAttribute[name.name="dangerouslySetInnerHTML"]',
          message:
            'dangerouslySetInnerHTML запрещён (FE-02). Форматированный текст — через renderMarkup() из @/lib/sanitize.',
        },
        {
          selector: 'MemberExpression[property.name="innerHTML"]',
          message: 'Присваивание innerHTML запрещено (FE-02): разметка собирается в JSX.',
        },
        {
          selector: 'CallExpression[callee.property.name="localStorage"]',
          message: 'Токены не хранятся в localStorage (SEC-09).',
        },
      ],

      // Типы данных API берутся из сгенерированного клиента и не описываются
      // руками, поэтому any не нужен нигде.
      '@typescript-eslint/no-explicit-any': 'error',
      '@typescript-eslint/consistent-type-imports': [
        'error',
        { prefer: 'type-imports', fixStyle: 'inline-type-imports' },
      ],
      '@typescript-eslint/no-unnecessary-condition': 'off',
      '@typescript-eslint/restrict-template-expressions': [
        'error',
        { allowNumber: true, allowBoolean: false, allowNullish: false },
      ],
    },
  },
  {
    // Тесты и конфигурация сборки исполняются в Node, а не в браузере.
    files: ['tests/**/*.{ts,tsx}', 'e2e/**/*.ts', '*.config.ts'],
    languageOptions: { globals: { ...globals.node, ...globals.browser } },
    rules: {
      '@typescript-eslint/no-non-null-assertion': 'off',
    },
  },
  {
    // Провайдер и хук доступа к нему живут в одном файле сознательно: разносить
    // их по разным модулям ради горячей перезагрузки — цена выше выгоды.
    files: [
      'src/components/*-provider.tsx',
      'src/components/ui/**',
      'src/features/auth/session.tsx',
      'src/router.tsx',
    ],
    rules: { 'react-refresh/only-export-components': 'off' },
  },
  {
    // Сгенерированный клиент под правила не подпадает: его формирует orval, и
    // править его руками нельзя — изменения затрутся следующей генерацией.
    files: ['src/api/**'],
    rules: {
      '@typescript-eslint/no-unsafe-assignment': 'off',
      '@typescript-eslint/no-unsafe-argument': 'off',
      '@typescript-eslint/no-unsafe-return': 'off',
    },
  },
);
