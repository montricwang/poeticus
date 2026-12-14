import { zhCN } from '@clerk/localizations/zh-CN'

const title = {
  fontFamily: 'var(--font-literary)',
  fontSize: '1.25rem',
  lineHeight: '1.5',
  fontWeight: 500,
  letterSpacing: '0.04em',
}
const control = { minHeight: '2.5rem', borderRadius: 'calc(var(--radius) - 2px)' }
const input = {
  ...control,
  fontSize: '1rem',
  boxShadow: 'inset 0 0 0 1px color-mix(in srgb, var(--foreground) 30%, transparent)',
}

// Clerk 弹窗挂在应用外层，直接引用 html 上的明暗主题变量。
export const clerkAppearance = {
  options: { socialButtonsPlacement: 'bottom' },
  variables: {
    fontFamily: 'var(--font-sans)',
    fontFamilyButtons: 'var(--font-sans)',
    fontSize: '0.875rem',
    spacing: '1rem',
    borderRadius: 'var(--radius)',
    colorBackground: 'var(--background)',
    colorForeground: 'var(--foreground)',
    colorPrimary: 'var(--primary)',
    colorPrimaryForeground: 'var(--primary-foreground)',
    colorMuted: 'var(--muted)',
    colorMutedForeground: 'var(--muted-foreground)',
    colorNeutral: 'var(--foreground)',
    colorInput: 'var(--background)',
    colorInputForeground: 'var(--foreground)',
    // Clerk 会在边框和徽标上再混入透明度，用前景色作为混色基准。
    colorBorder: 'var(--foreground)',
    colorRing: 'var(--ring)',
    colorDanger: 'var(--destructive)',
  },
  elements: {
    cardBox: { borderRadius: 'var(--radius)' },
    headerTitle: title,
    navbar: { '& h1': title },
    navbarMobileMenuButton: { fontFamily: title.fontFamily, fontWeight: 500 },
    badge: { color: 'var(--foreground)', background: 'var(--muted)' },
    pageScrollBox: { background: 'var(--background)' },
    headerSubtitle: { fontSize: '0.875rem', lineHeight: '1.6' },
    formFieldLabel: { fontSize: '0.875rem', fontWeight: 500 },
    formFieldInput: input,
    otpCodeFieldInput: input,
    formButtonPrimary: {
      ...control,
      fontSize: '0.875rem',
      fontWeight: 500,
      backgroundImage: 'none',
    },
    footerActionLink: {
      color: 'var(--foreground)',
      textDecoration: 'underline',
      textDecorationColor: 'var(--editorial-red)',
      textUnderlineOffset: '0.25em',
      fontWeight: 500,
    },
    userButtonPopoverActionButtonText: { fontSize: '0.875rem', fontWeight: 500 },
    profileSectionTitleText: { fontSize: '0.875rem', fontWeight: 500 },
  },
} as const

const emailCode = {
  title: '输入邮箱验证码',
  subtitle: '请查收邮件，输入六位验证码。',
  formTitle: '验证码',
  resendButton: '重新发送验证码',
}

export const clerkLocalization = {
  ...zhCN,
  badge__primary: '主邮箱',
  footerActionLink__useAnotherMethod: '换一种登录方式',
  formFieldLabel__emailAddress: '邮箱',
  formFieldLabel__emailAddress_username: '邮箱或用户名',
  formFieldInputPlaceholder__emailAddress: '请输入邮箱地址',
  formFieldInputPlaceholder__emailAddress_username: '请输入邮箱或用户名',
  formFieldInputPlaceholder__username: '请输入用户名',
  formFieldInputPlaceholder__password: '请输入密码',
  formFieldInputPlaceholder__signUpPassword: '请设置密码',
  signIn: {
    ...zhCN.signIn,
    start: {
      ...zhCN.signIn?.start,
      title: '登录 Poeticus',
      subtitle: '登录后，继续上次的共读。',
      actionText: '还没有账号？',
    },
    password: { ...zhCN.signIn?.password, title: '输入密码', actionLink: '换一种登录方式' },
    alternativeMethods: {
      ...zhCN.signIn?.alternativeMethods,
      blockButton__emailCode: '发送验证码至 {{identifier}}',
    },
    emailCode,
  },
  signUp: {
    ...zhCN.signUp,
    start: {
      ...zhCN.signUp?.start,
      title: '注册 Poeticus',
      subtitle: '创建账号，保存私人会话。',
      actionText: '已有账号？',
    },
    emailCode: { ...emailCode, formSubtitle: '验证码已发送到你的邮箱。' },
  },
  userButton: {
    ...zhCN.userButton,
    action__manageAccount: '管理账号',
    action__signOut: '退出登录',
  },
  userProfile: {
    ...zhCN.userProfile,
    navbar: {
      ...zhCN.userProfile?.navbar,
      title: '账号管理',
      description: '管理个人资料与安全设置',
      account: '个人资料',
    },
    start: {
      ...zhCN.userProfile?.start,
      headerTitle__account: '个人资料',
      emailAddressesSection: {
        ...zhCN.userProfile?.start?.emailAddressesSection,
        title: '邮箱',
        primaryButton: '添加邮箱',
      },
      connectedAccountsSection: {
        ...zhCN.userProfile?.start?.connectedAccountsSection,
        title: '已关联的账号',
        primaryButton: '关联账号',
      },
      dangerSection: { title: '删除账号', deleteAccountButton: '删除账号' },
    },
  },
} satisfies typeof zhCN
